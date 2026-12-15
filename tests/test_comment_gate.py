#!/usr/bin/env python3
"""Tests for the comment gate (``celestia_devtools.lint.comment_gate``).

The gate exists because three consecutive seam PRs shipped correct code and
wrong prose (hikari #1476 / #1478 / #1482). Its design fixes three negative
controls, and all three are pinned here:

1. **a known positive must pass** — the real corpus of the four merged
   seam-pin files (27 documented vocabulary hits; the checked-in fixtures are
   those files verbatim, so the case is recomputable without hikari checked
   out);
2. **a known negative must red** — the ``@vite-ignore`` sentence from #1482
   (with its mutation name removed), exactly on its line;
3. **zero production must still fail** — a scan that finds nothing while the
   diff HAS a comment line refuses (an independent re-count of the diff is the
   witness); a diff that adds no comment line of its own is a loud skip (#371).

The corpus control is deliberately split into two cases. ``test_file_lane_*``
measures the scanner on the raw files (the shape the design document probed:
how many lines even hit the vocabulary). ``test_diff_lane_*`` measures the gate
on a diff of those files with the mutation-table marker the corpus needs added,
and THAT one is the "known positive passes" control — because the unmodified
corpus does not pass, and pretending otherwise would be the exact
prose-vs-fact failure the gate was built to catch. The measured numbers in both
cases are pinned verbatim so a silent drop shows up as a red, not as a quieter
report.
"""

from __future__ import annotations
import argparse
import subprocess
import sys
from pathlib import Path
import pytest
from celestia_devtools.lint import comment_gate

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "comment_gate"

#: The four merged seam-pin files, checked in verbatim (hikari @ f9e22fd4).
CORPUS = ("useHighlight.coldPath.test.ts", "useHighlight.hostSurface.test.ts", "qrHostSurface.test.ts", "scene3dHostSurface.test.ts")

#: The measured corpus baseline (see the module docstring). A change here means
#: either the vocabulary moved or the fixtures were edited — both need a reason.
CORPUS_HITS = 38
CORPUS_NON_COMMENT_HITS = 2

#: The #1482 sentence that was false in production and true only after the fix:
#: the claim about what ``@vite-ignore`` did to ``vi.mock``. With its mutation
#: name stripped it is a pure claim from memory — the known negative.
VITE_IGNORE_CLAIM = "A `/* @vite-ignore */` here would silence the bundler's static analysis"

def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding = "utf-8")

def _as_added_diff(name: str, text: str | None = None, extra_rows: str = "") -> str:
    """A diff that adds the whole file (every line is ``+``)."""
    body = (text if text is not None else _fixture(name)).splitlines()

    if extra_rows:
        body = extra_rows.splitlines() + body

    header = f"diff --git a/{name} b/{name}\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(body)} @@"
    return "\n".join([header, *[("+" + line) for line in body]]) + "\n"

#: The anchor a PR's body carries: a reference to the mutation table plus one
#: of its rows. Applied to every corpus section that holds a claim.
_TABLE_ANCHOR = ("// Mutation table (PR body):", "// | mutation | drop the guard, or invert the matrix | 2 green |")

def _add_claim_diff(comment_line: str, anchor: str | None = None, path: str = "packages/vue/src/a.test.ts") -> str:
    """A minimal diff with one comment line and an optional anchor line."""
    lines = [comment_line]

    if anchor is not None:
        lines.append(anchor)

    body = "\n".join(("+" + line) for line in lines)
    header = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,0 +1,{len(lines)} @@"
    return header + "\n" + body + "\n"

class test_vocabulary:
    """The word list is data, and its whole surface is pinned here."""

    def test_design_terms_present(self):
        # The design document's list, verbatim. Deleting any one of these is a
        # rule change and must red this assertion.
        for term in ("measured", "verified", "reds", "does not", "catches", "only when", "never", "抓住", "抓不住", "只在"):
            assert any((term == entry.lower()) or (term in entry.lower()) for entry in comment_gate.BEHAVIOUR_TERMS), term

    def test_cjk_time_form_is_a_regex_fragment(self):
        # `只有 … 时才` cannot be a literal (the subject sits in the middle).
        assert any(".*" in entry for entry in comment_gate.BEHAVIOUR_TERMS)
        assert comment_gate.behaviour_terms("只有 load 失败时才重试")

    @pytest.mark.parametrize("line", ["// this pin catches a later reload", "// does NOT produce a second build", "// Scope, precisely (measured):", " * reds this case plus the two below", "# Measured on the CI lane", "-- only when the flag is set", "<!-- verified here -->", ";; always"])
    def test_comment_forms_are_seen(self, line):
        assert comment_gate.behaviour_terms(line)
        assert comment_gate.comment_body(line) is not None

    @pytest.mark.parametrize("line", ["// a well-named helper", "expect(x).toBe(1);", "#[allow(dead_code)]", "const moved = true;"])
    def test_ordinary_text_is_not_a_claim(self, line):
        assert comment_gate.behaviour_terms(line) == ()

    def test_code_lines_are_never_claims(self):
        # The corpus has two real code lines that match the vocabulary (`as
        # [never]`). They are not comments, so they are never claims — that is
        # the whole reason the scanner looks at comment text only.
        code = 'if (name !== EXPORT) return rawBuild(...(args as [never]));'
        assert comment_gate.behaviour_terms(code)
        assert comment_gate.comment_body(code) is None

    def test_comment_forms_are_not_code(self):
        assert comment_gate.comment_body("expect(measured).toBe(1)") is None
        assert comment_gate.comment_body("  const verified = true;") is None

#: Shapes that must NOT anchor a claim. The prose sentence is the important one:
#: "this pin catches X" is the very claim the gate exists to challenge.
NON_ANCHOR_LINES = ("// MUT:", "// MUT:   ", "// mutate:", "// Scope, precisely: this pin catches the argument being dropped.", "// measured: deleting the version bump kept the warmed pins green", "// nothing to see here", "expect(x).toBe(1);")

class test_anchor_shapes:
    """A claim is anchored by an id, a table reference, or a real table row."""

    @pytest.mark.parametrize("line", ["// MUT: drop-the-capabilities-argument", "// mut: guard-removed", "// MUTATE: replace-the-surface-call", "// mutate: invert-the-matrix", "// see the mutation table in the PR body", "// 见 PR 正文的变异表", "// | drop the guard | 3 red |", "// - drop the guard → 3 red", "// 2. invert the door order: the pin stays green"])
    def test_anchor_forms(self, line):
        assert comment_gate.is_anchor(line), line

    @pytest.mark.parametrize("line", NON_ANCHOR_LINES)
    def test_non_anchors(self, line):
        assert not comment_gate.is_anchor(line), line

    def test_only_comment_text_can_anchor(self):
        """A code line carrying `MUT:` inside a string is not a mutation record.

        Review round 4 found the escape: `_anchor_text` fell back to the RAW
        line when the line was not a comment, so a content line `+// MUT: x`
        (a code line, in a test file) anchored a neighbouring claim.
        """

        for probe in ("+// MUT: planted", '  const note = "MUT: in a string";', "  setup({ MUT: true });"):
            assert not comment_gate.is_anchor(probe), probe

    def test_genuine_double_plus_content_is_not_rewritten(self):
        """Content `++counter;` arrives as `+++counter;` and must stay `++counter;`.

        Round 4 caught an earlier `_content` stripping a leading `+` from every
        `++…` body "to undo quoting", which mangled exactly this shape. Real
        `git diff -U0` confirms the rule: the hunk line is marker + content.
        """
        diff = _single_hunk("+++counter;\n+// measured: the claim\n", count = 2)
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 1
        assert [claim.line for claim in report.claims] == [2]
        assert comment_gate._content("+counter;") == "+counter;"

    def test_a_code_line_cannot_anchor_a_claim_in_a_real_diff(self):
        """The round-4 escape, end to end.

        The escape needed an added line whose FILE CONTENT is `+// MUT: x` — a
        code line, which git spells `++// MUT: x`. (`+// MUT: x` in the diff is
        a real comment, so it is not the shape.) With the fallback gone, that
        code line no longer certifies the claim below it.
        """
        diff = _single_hunk("++// MUT: planted inside a code line\n+// measured: the claim\n", count = 2)
        assert len(comment_gate.check_diff(diff).claims) == 1

    def test_bare_mut_prefix_does_not_anchor(self):
        # `MUT:` with no id names nothing. The next line is a claim, so the
        # whole block must report rather than pass on a dangling prefix.
        diff = _add_claim_diff("// catches the reload", anchor = "// MUT:")
        report = comment_gate.check_diff(diff)
        assert len(report.claims) == 1

class test_scope:
    """Only test files, only comments, only added or modified lines."""

    @pytest.mark.parametrize("path", ["packages/vue/src/useHighlight.test.ts", "packages/vue/src/useHighlight.spec.tsx", "src/repository_test.py", "tests/test_thing.py", "pkg/test/helpers.ts", "pkg/tests/deep/helpers.ts", "pkg/__tests__/helpers.js",
        # #376: a `test_*.py` in a SUBDIRECTORY is a test file — the `^`
        # anchor bound it to the repo root only, so a changed
        # `scripts/icons/test_foo.py` contributed zero scanned lines and the
        # gate caught nothing over a real test file. (MUT:376 — restoring
        # the `^`-only alternative reds these two cases and no others.)
        "scripts/icons/test_lucide_map.py", "a/b/test_c.py"])
    def test_test_paths(self, path):
        assert comment_gate.is_test_path(path)

    @pytest.mark.parametrize("path", ["packages/vue/src/useHighlight.ts", "src/celestia_devtools/vcs/pr_gate.py", "docs/measured.md", "tests/fixtures/helper.ts"])
    def test_non_test_paths(self, path):
        # `tests/fixtures/...` is a data tree, not a test module: the segment
        # rule looks at DIRECTORY segments, so `tests` does match — this case
        # documents the deliberate over-inclusion rather than pretending.
        assert comment_gate.is_test_path(path) == path.startswith("tests/")

    def test_production_comments_are_out_of_scope(self):
        # The false claim this gate was built from lived in PRODUCTION code
        # (`useHighlight.ts`). The gate does not cover it: production comments
        # are where `never` / `always` appear in ordinary prose, and a scanner
        # over them would trade one real signal for a flood of noise.
        diff = _add_claim_diff("// measured: it did NOT actually break vi.mock", path = "packages/vue/src/useHighlight.ts")
        report = comment_gate.check_diff(diff)
        assert report.claims == ()
        assert report.scanned_lines == 0

    def test_a_context_comment_is_not_a_claim_but_can_anchor(self):
        """Context lines are geometry and anchors — never claims.

        Round 3 measured the opposite: a context comment was reported as a
        claim while `scanned_lines` stayed 0, so one diff produced "1 claim"
        and "zero comment lines scanned" at the same time.
        """
        body = " // measured: this catches it\n-x\n+y\n"
        diff = _single_hunk(body, start = 1, count = 2, old_count = 2)
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 0
        assert report.claims == ()

    def test_a_context_anchor_still_binds_an_added_claim(self):
        body = " // MUT: context-anchor\n-x\n+// measured: this catches it\n"
        diff = _single_hunk(body, start = 1, count = 2, old_count = 2)
        assert comment_gate.check_diff(diff).claims == ()

    def test_removed_lines_are_not_scanned(self):
        # A claim the PR DELETES cannot block the PR.
        diff = "diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n@@ -1,2 +1,2 @@\n-// measured: this pin catches it\n+// a neutral comment\n expect(1).toBe(1);\n"
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 1
        assert report.claims == ()

    def test_anchor_in_a_distant_hunk_does_not_bind(self):
        # Hunks of one file are context for each other (the window is measured
        # in FILE lines), but a table 200 lines further down is outside ±10 and
        # must not excuse the claim.
        far = "diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n@@ -1,0 +1,1 @@\n+// measured: the pin catches it\n@@ -200,0 +200,1 @@\n+// MUT: somewhere-else\n"
        report = comment_gate.check_diff(far)
        assert len(report.claims) == 1

    def test_anchor_in_a_nearby_hunk_binds(self):
        # Same file, two hunks, anchor five file lines below the claim: hunks
        # are not block boundaries (measured while writing these tests: they are
        # three lines apart in the patch and a dozen apart in the file).
        near = "diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n@@ -1,0 +1,1 @@\n+// measured: the pin catches it\n@@ -6,0 +6,1 @@\n+// MUT: nearby-hunk\n"
        assert comment_gate.check_diff(near).claims == ()

class test_relocated_prose_and_the_skip_lane:
    """#371: a comment-free test diff gets a witnessed skip, never a silent one. MUT:398-shape-b-lane

    On master a mechanical rustfmt PR sat blocked on two refusals: a
    re-indented comment was judged as prose the PR wrote (and somebody else's
    sentence was asked for an anchor), and a test-file change with no comment
    at all hit "zero comment lines scanned". Only the second is fixed here:
    the skip is allowed when an independent re-count of the diff also finds
    nothing, so a broken extractor still refuses. The first is deliberately
    NOT fixed — a moved line is still judged, because every cut of an
    exemption let a claim carried away from its anchor pass (two rounds of
    review, shape A). The tests below pin both halves.
    MUT:371-recount-refuses -- deleting the re-count's refusal arm reds
    test_zero_candidate_lines_refuses.
    """

    def test_a_re_indented_comment_is_still_judged(self):
        """Shape A is DELIBERATELY not implemented in this PR, and this is the pin.

        A formatter re-indents a pre-existing comment; the text is byte-identical
        and only the indentation moved. The diff cannot tell that from a claim the
        PR carried away from the anchor that pinned it, and review round 1 of
        #398 measured both mistakes in the two directions — exempting by text let
        a moved claim through, keying on the line number exempted nothing on the
        real rustfmt PRs (their offsets run to 67 lines). So the line is judged,
        and no count of such lines is kept: a relocated line is also a scanned
        line, so the branch that would have printed it never ran (round 2).
        MUT:371-shape-a -- implementing the text-only exemption makes this a
        skip and reds the test.

        When the anchor-travel rule lands as its own change, this test flips.
        MUT:371-shape-a -- implementing the text-only exemption again makes this
        a skip and reds the test.
        """
        diff = _single_hunk("-// measured on the 0.55 line: the clamp does not run for the first sample\n+    // measured on the 0.55 line: the clamp does not run for the first sample\n", start = 1, count = 1, old_count = 1)
        report = comment_gate.check_diff(diff)
        assert [claim.line for claim in report.claims] == [1]
        assert report.skipped is None

    def test_a_moved_anchor_still_anchors_a_neighbour(self):
        # Moving a MUT: row does not unanchor the claim beside it: the anchor is
        # text a reader sees, and the window is measured on file lines.
        diff = _single_hunk("-// MUT: clamp-guard\n+    // MUT: clamp-guard\n+// measured: this catches the clamp\n", start = 1, count = 2, old_count = 1)
        report = comment_gate.check_diff(diff)
        assert report.claims == ()

    def test_a_test_change_with_no_comment_skips_loudly(self):
        # The other #371 shape (hikari #1873's stock_snapshot.rs hunks, had
        # they stood alone): a test file reformatted, no comment line among
        # the additions.
        diff = _single_hunk("+expect(1).toBe(1);\n", count = 1)
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 0
        assert report.problems == ()
        assert report.ok
        assert report.skipped and ("independent re-count" in report.skipped), report.skipped

    def test_the_vocabulary_guard_still_refuses_a_neutral_new_comment(self):
        """The other branch #371 leaves alone, pinned where it can be seen.

        A comment this PR writes with no behaviour word in it trips the
        zero-vocabulary guard. That guard protects against a mis-typed pattern
        and is a different argument from this PR's; chest #3022 was waived for
        exactly this shape. When it is revisited, this is the test to flip.
        """
        diff = _single_hunk("+// a neutral comment this PR wrote\n", start = 1, count = 1)
        report = comment_gate.check_diff(diff)
        assert report.skipped is None
        assert any("zero behaviour-claim hits" in problem for problem in report.problems), report.problems

    def test_the_cli_announces_the_skip(self, tmp_path, capsys):
        # The skip is the verdict line, so `--quiet` keeps it. MUT:371-cli-skip --
        # deleting the skip print in main() reds this test.
        target = tmp_path / "p.diff"
        target.write_text(_single_hunk("+expect(1).toBe(1);\n"), encoding = "utf-8")
        assert comment_gate.main(["--diff", str(target), "--quiet"]) == 0
        out = capsys.readouterr().out
        assert ("⏭️" in out) and ("nothing to judge" in out)

    def test_a_quoted_header_path_is_still_a_test_file(self):
        """#398 round 1 S2: git quotes a header word for any non-ASCII path, and the parser must still see the file.

        With the bare-spelling pattern the path came back empty, the diff looked
        like "no test file here", and the gate skipped a diff whose claim master
        refused. The escape is ordinary (``core.quotePath`` defaults to true), so
        an unquoted-only parser is a fail-open on any repository with a
        non-ASCII filename.
        MUT:371-quoted-path -- reverting the header pattern to the bare form makes this a skip and reds the test.
        """
        diff = 'diff --git "a/tests/\346\265\213\350\257\225_clamp_test.py" "b/tests/\346\265\213\350\257\225_clamp_test.py"\n' '--- "a/tests/\346\265\213\350\257\225_clamp_test.py"\n' '+++ "b/tests/\346\265\213\350\257\225_clamp_test.py"\n' "@@ -1,0 +1,1 @@\n" "+# measured: this catches the clamp\n"
        header = [line for line in diff.splitlines() if line.startswith("diff --git")][0]
        assert comment_gate._header_paths(header) == ("tests/测试_clamp_test.py", "tests/测试_clamp_test.py")
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 1
        assert [claim.line for claim in report.claims] == [1]
        assert report.skipped is None

    def test_a_spaced_header_path_is_still_a_test_file(self):
        """#398 round 2 S0: git does not quote a space, so a path with one is a BARE word that the first cut's non-space-run pattern dropped. MUT:398-spaced-path

        The whole file fell out of the walker's view and a master refusal became
        a skip. The new-side word is now read from the right, spaces included;
        MUT:398-spaced-path-reds -- spelling it as a non-space run again makes this a skip again.
        """
        diff = "diff --git a/tests/my component.test.ts b/tests/my component.test.ts\n" "--- a/tests/my component.test.ts\n" "+++ b/tests/my component.test.ts\n" "@@ -1,0 +1,1 @@\n" "+// measured: this catches the clamp\n"
        assert comment_gate._header_paths("diff --git a/tests/my component.test.ts b/tests/my component.test.ts") == ("tests/my component.test.ts", "tests/my component.test.ts")
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 1
        assert [claim.path for claim in report.claims] == ["tests/my component.test.ts"]
        assert report.skipped is None

    def test_a_mixed_quoting_header_splits_both_words(self):
        # A quoted old word with a bare new one, and the reverse: the separator
        # is one space and either word may hold spaces of its own.
        assert comment_gate._header_paths('diff --git "a/old name.py" b/new name.py') == ("old name.py", "new name.py")
        assert comment_gate._header_paths('diff --git a/bare name.py "b/quoted name.py"') == ("bare name.py", "quoted name.py")

    def test_the_witness_counts_every_added_comment_line(self, monkeypatch):
        """#398 round 3 S0: the witness must count what the walker judges — every added comment line, moved or not.

        A re-indent-only diff has added comment lines whose text the same file
        lost. An earlier witness subtracted those (a leftover of the dropped
        relocation rule), answered 0 where the walker judges N, and so SKIPPED
        when the walker was broken — the one case it exists for. The fixture is
        that shape in miniature; chest #3020 is the real instance.
        MUT:398-witness-subtracts-moved -- making the re-count drop lines whose text was removed makes the stubbed run skip and reds this test.
        """
        reindent = _single_hunk("-// measured on the 0.55 line: the clamp does not run\n+    // measured on the 0.55 line: the clamp does not run\n", start = 1, count = 1, old_count = 1)
        assert comment_gate._recount_added_comment_lines(reindent) == 1
        monkeypatch.setattr(comment_gate, "scan_diff", lambda diff, contents = None: ([], 0, 0, []))
        report = comment_gate.check_diff(reindent)
        assert (not report.ok) and (report.skipped is None), (report.skipped, report.problems)

    def test_the_witness_keeps_docstring_state_across_hunks(self):
        """#398 round 7: the docstring state must survive a hunk boundary, a predicate a mutation could remove with the suite still green.

        A block opened in one hunk and still open in the next makes the later
        prose lines prose; clearing the state at every @@ loses them. The
        never-closed case needs no floor of its own — every line that OPENS a
        block is a comment line the classifier sees — so the second fixture
        pins that classification carries it, not a guard.
        MUT:398-witness-cross-hunk -- clearing the state at every @@ makes the first assertion 1 instead of 2.
        """
        NL = chr(10)
        q3 = chr(34) * 3
        across = NL.join(["diff --git a/tests/x_test.py b/tests/x_test.py", "--- a/tests/x_test.py", "+++ b/tests/x_test.py", "@@ -1,2 +1,3 @@", " def t():", "     " + q3 + "Doc.", "+    measured: first prose", "@@ -9,2 +10,3 @@", "     still inside", "+    measured: second prose", ""])
        assert comment_gate._recount_added_comment_lines(across) == 2
        # An opener the hunks never close is still a comment line the
        # classifier sees, so the count is carried by classification, not by a
        # floor. A floor existed and round 7's mutation lane deleted it with the
        # whole suite green: nothing could reach it.
        unclosed = NL.join(["diff --git a/tests/y_test.py b/tests/y_test.py", "--- a/tests/y_test.py", "+++ b/tests/y_test.py", "@@ -1,0 +1,2 @@", "+" + q3 + "Header that never closes", "+    measured: prose inside", ""])
        assert comment_gate._recount_added_comment_lines(unclosed) == 2

    def test_the_witness_sees_a_docstring_continuation(self):
        """#398 round 3 S1: the walker also judges docstring CONTINUATION lines, so the witness must too.

        A hunk that adds prose inside a docstring adds no line the per-line
        classifier sees. An earlier witness answered 0 there while the walker
        judged 1, so a broken walker skipped where master refused.

        The fixture is a block that OPENS AND CLOSES inside the shown lines, so
        the never-closed floor cannot be what makes the count non-zero: the
        count above zero is the docstring-state arm itself. Round 5's mutation
        lane proved that distinction was missing — the previous fixture used a
        never-closed block, so the pin owned the floor and not the arm.
        MUT:398-witness-docstring -- dropping the was_inside arm makes the first assertion 0 and reds the test.
        """
        q3 = chr(34) * 3
        NL = chr(10)
        closed = NL.join(["diff --git a/tests/x_test.py b/tests/x_test.py", "--- a/tests/x_test.py", "+++ b/tests/x_test.py", "@@ -1,3 +1,5 @@", " def t():", "     " + q3 + "Doc.", "+    measured: this catches one", "+    measured: this catches two", "     " + q3, "     assert 1", ""])
        assert comment_gate._recount_added_comment_lines(closed) == 2
        # the same lines OUTSIDE any docstring are code and count for nothing
        outside = NL.join(["diff --git a/tests/x_test.py b/tests/x_test.py", "--- a/tests/x_test.py", "+++ b/tests/x_test.py", "@@ -1,3 +1,5 @@", " def t():", "     x = 1", "+    y = 1", "+    z = 1", "     assert x", "     return x", ""])
        assert comment_gate._recount_added_comment_lines(outside) == 0

    def test_the_witness_does_not_let_removed_or_context_lines_carry_state(self):
        """#398 round 5 S2: the witness's two line-class guards, each with its own observable effect.

        A REMOVED line must not drive the docstring state (a removed opener
        would make later plain code look like prose) and a CONTEXT line must
        not be counted (it is not something this diff adds). Both mutations
        leave the old fixture green; each changes one probe below.
        MUT:398-witness-minus-state -- letting a removed line update the state makes the first probe 1 and reds the test.
        MUT:398-witness-context-count -- dropping the plus-only guard makes the second probe 1 and reds the test.
        """
        NL = chr(10)
        q3 = chr(34) * 3
        minus_opens = NL.join(["diff --git a/tests/x_test.py b/tests/x_test.py", "--- a/tests/x_test.py", "+++ b/tests/x_test.py", "@@ -1,2 +1,2 @@", "-    " + q3 + "Doc.", "+    plain code 1", "     x = 1", "     y = 2", ""])
        assert comment_gate._recount_added_comment_lines(minus_opens) == 0
        context_comment = NL.join(["diff --git a/tests/a.test.ts b/tests/a.test.ts", "--- a/tests/a.test.ts", "+++ b/tests/a.test.ts", "@@ -1,2 +1,2 @@", "-// measured: gone", " // measured: kept context", " expect(1).toBe(1);", ""])
        assert comment_gate._recount_added_comment_lines(context_comment) == 0

    def test_the_witness_ignores_removed_lines(self):
        """#398 round 4: a removal is not an addition.

        A mutation that treats a minus line as a plus line left every test
        green, so the branch was unowned. It is pinned here: the same text
        removed and not re-added must count as zero, and the same text moved
        (removed and re-added) must count as one.
        MUT:398-witness-removals -- renaming the removal's prefix to + makes the first assertion 1 and reds the test.
        """
        NL = chr(10)
        only_removal = NL.join(["diff --git a/a.test.ts b/a.test.ts", "--- a/a.test.ts", "+++ b/a.test.ts", "@@ -1,1 +1,0 @@", "-// measured: this catches it", ""])
        assert comment_gate._recount_added_comment_lines(only_removal) == 0
        moved = NL.join(["diff --git a/a.test.ts b/a.test.ts", "--- a/a.test.ts", "+++ b/a.test.ts", "@@ -1,0 +1,1 @@", "+    // measured: this catches it", ""])
        assert comment_gate._recount_added_comment_lines(moved) == 1

    def test_the_recount_is_order_free(self):
        """#398 round 1 S1 / round 2 S1: git lists a moved block's additions before its removals, so a count that decides while walking disagrees with the walker.

        Both orders must give the re-count the same answer, and that answer is
        the number of added comment lines — one here, moved or not. Round 3
        found the witness still subtracting "lines the file lost", a leftover of
        the dropped relocation rule: on a re-indent-only diff it answered 0
        while the walker judged seven, so a broken walker skipped where master
        refused (S0, measured on chest #3020). The witness counts what the
        walker judges, nothing else.
        MUT:398-recount-order -- deciding the count inside the walk, or subtracting removed text again, changes one of the two answers and reds this test.
        """
        down = _diff(_hunk("-// measured: the clamp does not run\n", start = 1, count = 0, old_count = 1), _hunk("+// measured: the clamp does not run\n", start = 60, count = 1))
        up = _diff(_hunk("+// measured: the clamp does not run\n", start = 3, count = 1), _hunk("-// measured: the clamp does not run\n", start = 60, count = 0, old_count = 1))
        assert comment_gate._recount_added_comment_lines(down) == comment_gate._recount_added_comment_lines(up) == 1

        for diff in (down, up):
            report = comment_gate.check_diff(diff)
            assert (report.scanned_lines, len(report.claims)) == (1, 1), (report.scanned_lines, [c.line for c in report.claims])

    def test_the_recount_ignores_removals_and_non_test_files(self):
        """#398 round 2, the two recount filters that no test pinned.

        M1 (count minus lines too) and M4 (drop the test-path filter) both left
        the suite green, so a broken walker over a deletion-shaped diff or a
        non-test diff would skip where the gate must refuse. Both filters are
        pinned here through the one place their answer reaches the verdict.
        MUT:398-recount-removals -- counting minus lines makes the first assertion see 1 and reds the test.
        MUT:398-recount-test-path -- dropping the test-path filter makes the second assertion see 1 and reds the test.
        """
        removal_only = _diff(_hunk("-// measured: this catches it" + chr(10), start = 1, count = 0, old_count = 1))
        assert comment_gate._recount_added_comment_lines(removal_only) == 0
        non_test = "diff --git a/a.ts b/a.ts" + chr(10) + "--- a/a.ts" + chr(10) + "+++ b/a.ts" + chr(10) + "@@ -1,0 +1,1 @@" + chr(10) + "+// measured: this catches it" + chr(10)
        assert comment_gate._recount_added_comment_lines(non_test) == 0

    def test_the_skip_is_never_set_beside_a_refusal(self):
        """#398 round 2 M5/M6: the skip must be the WHOLE verdict.

        A diff that leaves a docstring open produces zero scanned lines AND a
        refusal; the walker is right to refuse, and a skip line printed beside
        it would misstate the verdict in the CLI and in the merge chain.
        MUT:398-skip-whole-verdict -- dropping the no-other-problems guard sets skipped beside the refusal and reds this test.
        """
        # The shape that reaches both arms at once: a Python test file whose
        # hunk-only walk cannot place line 1 (a refusal) and whose one added
        # line is not a comment (zero scanned, re-count zero).
        diff = "diff --git a/tests/x_test.py b/tests/x_test.py" + chr(10) + "--- a/tests/x_test.py" + chr(10) + "+++ b/tests/x_test.py" + chr(10) + "@@ -5,0 +5,1 @@" + chr(10) + "+x = 1" + chr(10)
        report = comment_gate.check_diff(diff)
        assert (report.scanned_lines == 0) and report.problems
        assert report.skipped is None, (report.skipped, report.problems)

    def test_a_quoted_new_file_path_is_read_on_the_new_file_lane(self):
        """#398 round 2 M9: a NEW file spells its path only on the plus-plus-plus line, quoted when non-ASCII.

        MUT:398-quoted-new-file -- reverting the new-file reader to a bare word makes the path unread and reds this test.
        """
        bs = chr(92)
        word = bs + "346" + bs + "265" + bs + "213_clamp_test.py"
        quoted = chr(34) + "b/tests/" + word + chr(34)
        assert comment_gate._new_file_path("+++ " + quoted) == ("tests/" + chr(0x6D4B) + "_clamp_test.py")
        assert comment_gate._new_file_path("+++ b/tests/plain_test.py") == "tests/plain_test.py"

    def test_the_shape_a_pins_refuse_rather_than_only_listing(self):
        """#398 round 2 M13: the shape-A pins asserted the claim list but not the verdict.

        MUT:398-shape-a-verdict -- adding a shape-A refusal arm beside the claims leaves the claim list intact; the ok and problems assertions here are what go red.
        """
        diff = _single_hunk("-// measured on the 0.55 line: the clamp does not run" + chr(10) + "+    // measured on the 0.55 line: the clamp does not run" + chr(10), start = 1, count = 1, old_count = 1)
        report = comment_gate.check_diff(diff)
        assert len(report.claims) == 1
        assert (not report.ok) and report.problems and (report.skipped is None)

    def test_a_bare_path_containing_b_slash_splits_at_the_real_separator(self):
        """#398 round 3 S1: a path may itself contain " b/", and the header has exactly one separating space.

        For an unrenamed file the two words name the same path, so the
        separator is the one space where old[2:] equals new[2:]. Searching
        from the right split tests/my b/plain.txt into "tests/my b/plain.txt
        b/tests/my" and "plain.txt", and the merge chain then found no test
        file and skipped the gate.
        MUT:398-b-slash-path -- reverting to rfind makes the first assertion mis-split and reds the test.
        """
        assert comment_gate._header_paths("diff --git a/tests/my b/plain.txt b/tests/my b/plain.txt") == ("tests/my b/plain.txt", "tests/my b/plain.txt")
        assert comment_gate._header_paths("diff --git a/tests/my b/x/y.test.ts b/tests/my b/x/y.test.ts") == ("tests/my b/x/y.test.ts", "tests/my b/x/y.test.ts")
        # a rename has no such space and still falls back to the rightmost one
        assert comment_gate._header_paths("diff --git a/old name.py b/new name.py") == ("old name.py", "new name.py")

    def test_the_new_file_word_drops_gits_trailing_tab(self):
        """#398 round 3 S3: git ends a spaced path's +++ line with a tab; it is not part of the path.

        MUT:398-plus-plus-tab -- keeping the tab makes the first assertion see a trailing tab and reds the test.
        """
        assert comment_gate._new_file_path("+++ b/src/my app/clamp.test.ts" + chr(9)) == "src/my app/clamp.test.ts"
        assert comment_gate._new_file_path("+++ b/x.test.ts") == "x.test.ts"

    def test_a_rename_into_a_b_slash_path_keeps_the_file(self):
        """#398 round 4 S0 (two lanes independently): a rename has no same-path space, and a diff --git-only split reads its new word from the right.

        For a rename into a path containing " b/" the rightmost candidate sits
        INSIDE the new word, so the header split mid-path and pr_gate._diff_paths
        handed the merge chain a non-test leaf: the whole comment gate was
        skipped where master refused a new unanchored claim. The ---/+++ lines
        name exactly one path each and are now the authority for every parser.
        MUT:398-rename-b-slash -- reading the new path from the diff --git split alone makes this mis-split and reds the test.
        """
        diff = _diff(_hunk("+// measured: this catches the reload" + chr(10), start = 1, count = 1)).replace("a/a.test.ts", "a/tests/old name.txt").replace("b/a.test.ts", "b/tests/my b/plain.txt")
        assert comment_gate._header_paths(diff.splitlines()[0]) == ("tests/old name.txt b/tests/my", "plain.txt")  # the diff --git split alone is wrong here, by construction
        assert [new for _old, new in comment_gate.iter_diff_files(diff)] == ["tests/my b/plain.txt"]
        report = comment_gate.check_diff(diff)
        assert [(claim.path, claim.line) for claim in report.claims] == [("tests/my b/plain.txt", 1)]

    def test_an_unprefixed_multi_file_diff_judges_every_file(self):
        """#398 round 9 S0 (two lanes): an unprefixed diff must not stop enumerating after its first file.

        Under diff.noprefix the diff --git lines do not parse, so the boundary
        came from the bare --- arm, which was gated on "not in a hunk". The
        first file's @@ set that flag and no later file could open: both roads
        agreed on a one-file list and a new unanchored claim in the second file
        was skipped where master refused. Any line that begins with diff --git
        now opens a section, because a hunk line always carries a prefix.
        MUT:398-noprefix-multi -- gating the bare diff --git arm on "not in a hunk" again makes this a skip and reds the test.
        """
        NL = chr(10)
        unprefixed = NL.join(["diff --git src/app.ts src/app.ts", "--- src/app.ts", "+++ src/app.ts", "@@ -0,0 +1 @@", "+// plain code", "diff --git tests/late_test.py tests/late_test.py", "--- tests/late_test.py", "+++ tests/late_test.py", "@@ -0,0 +1 @@", "+# measured: this catches it", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(unprefixed)] == ["src/app.ts", "tests/late_test.py"]
        report = comment_gate.check_diff(unprefixed)
        assert [(claim.path, claim.line) for claim in report.claims] == [("tests/late_test.py", 1)]
        assert (not report.ok) and (report.skipped is None)
        # a diff --git row quoted INSIDE added content carries the + prefix and is content
        quoted = NL.join(["diff --git a/tests/x.test.ts b/tests/x.test.ts", "--- a/tests/x.test.ts", "+++ b/tests/x.test.ts", "@@ -1,0 +1,2 @@", "+diff --git a/fake b/fake", "+// measured: real claim", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(quoted)] == ["tests/x.test.ts"]

    def test_a_test_file_changed_unprintably_is_refused_not_skipped(self):
        """#398 round 18 S0: a test file can change in a way the diff never prints (binary, or a -diff attribute). MUT:398-binary-test

        Both roads then count zero visible lines and agree, and the skip would
        call it "nothing to judge" when the hidden content could carry a claim.
        A test-path section carrying a binary marker is refused.
        MUT:398-binary-test -- dropping the binary guard turns this into a skip and reds the test.
        """
        NL = chr(10)
        hidden = NL.join(["diff --git a/.gitattributes b/.gitattributes", "new file mode 100644", "--- /dev/null", "+++ b/.gitattributes", "@@ -0,0 +1,1 @@", "+tests/rendered_test.py -diff", "diff --git a/tests/rendered_test.py b/tests/rendered_test.py", "index 1..2 100644", "--- a/tests/rendered_test.py", "+++ b/tests/rendered_test.py", "Binary files a/tests/rendered_test.py and b/tests/rendered_test.py differ", ""])
        report = comment_gate.check_diff(hidden)
        assert (not report.ok) and (report.skipped is None)
        assert any(("cannot judge" in problem) and ("refusing" in problem) for problem in report.problems), report.problems
        # the refusal names the way out, like the truncated-diff refusal beside it
        # the message names no waiver token at all, so no paste of it can parse
        assert not any('comment-gate-waiver' in problem.lower() for problem in report.problems), report.problems
        assert any("One body entry covers every comment-gate refusal in this PR, so anchor or fix the rest first" in problem for problem in report.problems), report.problems
        assert any("merge chain can release it" in problem.lower() for problem in report.problems), report.problems
        assert any("local run has no PR body" in problem for problem in report.problems), report.problems
        assert any("cannot waive it" in problem for problem in report.problems), report.problems
        # the false exit is absent too: a split-off PR meets the identical refusal
        lowered = [problem.lower() for problem in report.problems]
        elsewhere = ('split', 'own pr', 'separate pr', 'another pr', 'follow-up pr', 'its own branch', 'second pr', 'new pr')
        assert not any(word in p for p in lowered for word in elsewhere), report.problems
        # a content-free rename into a test path is NOT hidden content: it still skips
        pure = NL.join(["diff --git a/src/f.ts b/tests/my b/R.md", "similarity index 100%", "rename from src/f.ts", "rename to tests/my b/R.md", ""])
        assert comment_gate.check_diff(pure).skipped is not None

    def test_a_git_binary_patch_test_file_is_refused_too(self):
        """The second spelling of an unprintable change: a GIT binary patch, with no

        ``Binary files ... differ`` line. Both roads still count zero visible lines,
        so without its own arm the guard would skip where the content is unreadable.
        """
        NL = chr(10)
        gitbin = NL.join(["diff --git a/tests/b.test.py b/tests/b.test.py", "--- a/tests/b.test.py", "+++ b/tests/b.test.py", "index 1..2 100644", "GIT binary patch", "literal 12", "RcmZ?wbhEHbRAas-00000", ""])
        report = comment_gate.check_diff(gitbin)
        assert (not report.ok) and (report.skipped is None)
        assert any("cannot judge" in problem for problem in report.problems), report.problems

    def test_a_combined_merge_diff_is_refused_not_skipped(self):
        """#398 round 17 S0: a combined diff spells its hunks with @@@ and prefixes a line per parent.

        Neither the hunk matcher nor the walker reads that shape, but the
        enumerator still finds the file - so the two roads agreed on a zero the
        walker never computed, and a diff that DOES add a comment line to a
        test file was skipped where master refused. Refuse instead of guessing.
        MUT:398-combined-diff -- dropping the combined-diff guard turns this into a skip and reds the test.
        """
        NL = chr(10)
        cc = NL.join(["diff --cc tests/x_test.py", "index 111..222", "--- a/tests/x_test.py", "+++ b/tests/x_test.py", "@@@ -1,5 -1,5 +1,6 @@@", "  context", "++# never silently pass", ""])
        report = comment_gate.check_diff(cc)
        assert (not report.ok) and (report.skipped is None)
        assert any(("reads two-way diffs only" in problem) and ("refuses rather than guess at a multi-parent hunk" in problem) for problem in report.problems), report.problems
        # Both carriers of a combined diff (the --diff file, and a --range spanning a
        # merge commit) are local runs with no PR body, so a waiver is an exit
        # nobody can take there: name the real one. The carriers are pinned in
        # test_which_ranges_carry_a_combined_diff.
        assert any("feed it the two-way diff" in problem for problem in report.problems), report.problems
        # neither the dashed nor the prose spelling may appear: a local run has no body
        assert not any(("comment-gate-waiver" in problem) or ("waiver" in problem.lower()) for problem in report.problems), report.problems
        elsewhere = ('split', 'own pr', 'separate pr', 'another pr', 'follow-up pr', 'its own branch', 'second pr', 'new pr')
        assert not any(word in problem.lower() for problem in report.problems for word in elsewhere), report.problems

    def test_which_ranges_carry_a_combined_diff(self, tmp_path):
        """Which ranges carry a combined diff into this gate, checked on a real repository.

        A range spanning a conflict-resolved merge commit (HEAD^!) and the --cc flag
        over an unresolved conflict both produce @@@ lines; --cc over a clean worktree
        yields none. This pins the facts the refusal text relies on.
        """
        NL = chr(10)
        repo = tmp_path / "cc"
        repo.mkdir()

        def git(*args):
            return subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=", "-c", "user.email=a@b", "-c", "user.name=t", *args], capture_output = True, text = True)

        def markers(text):
            return text.count("@@@ ") + text.count("diff --cc ")

        git("init", "-q")
        base = git("symbolic-ref", "--short", "HEAD").stdout.strip()
        (repo / "f.txt").write_text("base" + NL)
        git("add", ".")
        git("commit", "-qm", "base")
        git("checkout", "-qb", "side")
        (repo / "f.txt").write_text("side" + NL)
        git("commit", "-qam", "side")
        git("checkout", "-q", base)
        (repo / "f.txt").write_text("main" + NL)
        git("commit", "-qam", "main")
        git("merge", "-m", "merge", "side")  # conflicts
        unresolved = markers(git("diff", "--no-color", "-U0", "--cc").stdout)
        (repo / "f.txt").write_text("resolved" + NL)
        git("add", ".")
        git("commit", "-qm", "merge resolved")
        merge_span = markers(git("diff", "--no-color", "-U0", "HEAD^!").stdout)
        clean = markers(git("diff", "--no-color", "-U0", "--cc").stdout)
        assert (unresolved > 0) and (merge_span > 0) and (clean == 0), (unresolved, merge_span, clean)

    def test_the_file_lane_splits_on_lf_too(self):
        """#398 round 15 S2: the --file corpus lane reads a file with the same line semantics as the diff.

        A form feed inside a test file shifted every line number after it under
        str.splitlines(), so the anchor window was measured against the wrong
        lines. The lane now splits on LF alone, like the diff and the git-read
        file text: the form-feed line is ONE line, so a claim on the line after
        it keeps its real number.
        MUT:398-file-lane-lf -- going back to str.splitlines() shifts the claim to line 4 and reds the test.
        """
        FF = chr(12)
        NL = chr(10)
        text = NL.join(["# MUT:anchor", "x" + FF + "y", "# measured: a claim two lines below its anchor", ""])
        claims, hits = comment_gate.scan_file("tests/x_test.py", text)
        assert hits == 1, hits
        assert [claim.line for claim in claims] == [3], [claim.line for claim in claims]

    def test_a_gnu_label_with_a_timestamp_names_its_path(self):
        """#398 round 15 S2: a GNU diff -ruN label carries a TAB and a timestamp; the path ends at the first TAB.

        Only the +++ word's cut was pinned. The --- label carries the same
        suffix and is the old side of every section it opens.
        MUT:398-gnu-label-tab -- reverting the --- label's cut reds the test.
        """
        NL = chr(10)
        TAB = chr(9)
        gnu = NL.join(["--- tests/x_test.py" + TAB + "2024-01-01 00:00:00.000000000 +0000", "+++ tests/x_test.py" + TAB + "2024-01-02 00:00:00.000000000 +0000", "@@ -1,0 +1,1 @@", "+# measured: this catches it", ""])
        assert comment_gate.iter_diff_files(gnu) and list(comment_gate.iter_diff_files(gnu)) == [("tests/x_test.py", "tests/x_test.py")]
        report = comment_gate.check_diff(gnu)
        assert [(claim_.path, claim_.line) for claim_ in report.claims] == [("tests/x_test.py", 1)]
        # a GNU deletion: the old label is the only side that names the file
        gone = NL.join(["--- tests/gone_test.py" + TAB + "2024-01-01 00:00:00.000000000 +0000", "+++ /dev/null" + TAB + "2024-01-02 00:00:00.000000000 +0000", "@@ -1,1 +1,0 @@", "-# measured: gone", ""])
        assert comment_gate._diff_new_paths(gone) == ["tests/gone_test.py"]

    def test_a_crlf_diff_keeps_its_paths_clean(self):
        """#398 round 14 S2: a CRLF-terminated diff keeps its trailing CR under an LF-only split.

        The CR then rode on every header word, so a test path read as
        tests/x.py\\r, git could not produce the file text, and the gate refused
        "line 1 is not shown by the patch" where master was green. One trailing
        CR is stripped per line; a lone CR inside a line is still content.
        MUT:398-crlf-strip -- dropping the strip puts a CR back on the path and reds the test.
        """
        NL = chr(10)
        lf = NL.join(["diff --git a/tests/test_pr_gate.py b/tests/test_pr_gate.py", "--- a/tests/test_pr_gate.py", "+++ b/tests/test_pr_gate.py", "@@ -1,0 +1,1 @@", "+// measured: x", ""])
        crlf = lf.replace(NL, chr(13) + NL)
        assert [new for _old, new in comment_gate.iter_diff_files(crlf)] == ["tests/test_pr_gate.py"]
        report = comment_gate.check_diff(crlf)
        assert [(claim_.path, claim_.line) for claim_ in report.claims] == [("tests/test_pr_gate.py", 1)]
        # a lone CR inside a hunk line is content and must not end the line
        lone = NL.join(["diff --git a/tests/t.py b/tests/t.py", "--- a/tests/t.py", "+++ b/tests/t.py", "@@ -1,2 +1,3 @@", " a" + chr(13) + "b", "--- measured: old", "+# measured: this catches it", ""])
        assert len(comment_gate.split_diff_sections(lone)) == 1

    def test_a_hunk_line_carrying_a_form_feed_is_one_line(self):
        """#398 round 13 S0: git ends a line with LF only; str.splitlines() also ends one at FF, VT, NEL, LS and PS.

        A hunk line carrying a form feed was cut into a prefix-less fragment,
        which landed in the else arm, zeroed the hunk-body counters mid-body,
        and let a later removed line shaped like --- open a bogus section. Both
        walkers then answered zero and a master refusal became a skip.
        MUT:398-lf-only-split -- going back to str.splitlines() reds the test.
        """
        NL = chr(10)
        with_ff = NL.join(["diff --git a/tests/query_test.sql b/tests/query_test.sql", "--- a/tests/query_test.sql", "+++ b/tests/query_test.sql", "@@ -1,2 +1,3 @@", " keep" + chr(12), "--- measured: old row", "+// measured: this catches the reload", ""])
        assert len(comment_gate.split_diff_sections(with_ff)) == 1
        report = comment_gate.check_diff(with_ff)
        assert [(claim_.path, claim_.line) for claim_ in report.claims] == [("tests/query_test.sql", 2)]
        assert (not report.ok) and (report.skipped is None)

    def test_a_context_bearing_diff_keeps_every_file(self):
        """#398 round 12 S0 (three lanes): git's default -U3 diff carries context lines, and every fixture here was -U0.

        A hunk header's two counts each INCLUDE the context lines, so summing
        them over-counts the body by exactly that many; the body then never
        ended, the next diff --git line was eaten as content, and a multi-file
        diff collapsed to one section. The merge chain reads GitHub's -U3 diff,
        so it skipped the whole gate where master refused. The body is now
        consumed per side: a context line pays down both counts.
        MUT:398-context-body -- summing the two counts again makes this a skip and reds the test.
        """
        NL = chr(10)
        two_files = NL.join(["diff --git a/src/app.ts b/src/app.ts", "--- a/src/app.ts", "+++ b/src/app.ts", "@@ -1,3 +1,3 @@", " keep", "-old", "+new", " tail", "diff --git a/tests/test_x.py b/tests/test_x.py", "--- a/tests/test_x.py", "+++ b/tests/test_x.py", "@@ -1,0 +1,1 @@", "+# measured: this catches it", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(two_files)] == ["src/app.ts", "tests/test_x.py"]
        report = comment_gate.check_diff(two_files)
        assert [(claim_.path, claim_.line) for claim_ in report.claims] == [("tests/test_x.py", 1)]
        assert (not report.ok) and (report.skipped is None)
        # The same hunk followed by a content-free RENAME: that section carries
        # no ---/+++ label, so only the per-side count can open it. Under a
        # single summed counter the body never ends and the rename is lost.
        then_rename = NL.join(["diff --git a/src/app.ts b/src/app.ts", "--- a/src/app.ts", "+++ b/src/app.ts", "@@ -1,3 +1,3 @@", " keep", "-old", "+new", " tail", "diff --git a/src/old.py b/tests/renamed_test.py", "similarity index 100%", "rename from src/old.py", "rename to tests/renamed_test.py", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(then_rename)] == ["src/app.ts", "tests/renamed_test.py"]
        # a claim added inside a context-bearing hunk is judged at its file line
        inside = NL.join(["diff --git a/tests/test_x.py b/tests/test_x.py", "--- a/tests/test_x.py", "+++ b/tests/test_x.py", "@@ -1,3 +1,4 @@", " a", " b", "-c", "+c", "+ # measured: this catches it", " d", ""])
        assert [(claim_.path, claim_.line) for claim_ in comment_gate.check_diff(inside).claims] == [("tests/test_x.py", 4)]

    def test_a_no_newline_marker_inside_a_hunk_does_not_open_a_section(self):
        """#398 round 12: the backslash marker annotates the line before it; it carries no hunk prefix and must not open a file.

        git writes the marker after the last line of a side that lacks a trailing
        newline. It has no one-character prefix, so it is not content; it must
        not be read as a header either. The counters are only zeroed when the
        body is already exhausted, so a marker mid-body leaves the file intact.
        MUT:398-no-newline-marker -- making an unprefixed line open a section reds the test.
        """
        NL = chr(10)
        marker = chr(92) + " No newline at end of file"
        d = NL.join(["diff --git a/tests/test_x.py b/tests/test_x.py", "--- a/tests/test_x.py", "+++ b/tests/test_x.py", "@@ -1 +1 @@", "-old", marker, "+new", marker, "diff --git a/tests/y.py b/tests/y.py", "--- a/tests/y.py", "+++ b/tests/y.py", "@@ -1,0 +1,1 @@", "+# measured: y", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(d)] == ["tests/test_x.py", "tests/y.py"]
        assert [(claim_.path, claim_.line) for claim_ in comment_gate.check_diff(d).claims] == [("tests/y.py", 1)]

    def test_a_hunk_body_is_consumed_by_count_so_a_header_shaped_pair_stays_content(self):
        """#398 round 11 S0: a modified line whose old text starts with two dashes and new text with two pluses reads as --- and +++.

        By shape the pair is a GNU file header. Cutting there made the rest of
        the hunk belong to a bogus file, and both walkers dropped a new
        unanchored claim where master refused. A @@ header declares how many
        lines its body has; the body is consumed by that count, so nothing
        inside it is ever read as a header. The existing hunk-state pin only
        exercises a NON-adjacent pair; this is the adjacent one.
        MUT:398-hunk-body-count -- dropping the by-count consumption (cutting at the pair) makes this a skip and reds the test.
        """
        NL = chr(10)
        adjacent = NL.join(["diff --git a/tests/test_thing.py b/tests/test_thing.py", "--- a/tests/test_thing.py", "+++ b/tests/test_thing.py", "@@ -1 +1 @@", "--- old marker", "+++ new marker", "@@ -3,0 +4 @@ def test_x():", "+    # never returns here", ""])
        assert len(comment_gate.split_diff_sections(adjacent)) == 1
        report = comment_gate.check_diff(adjacent)
        assert [(claim_.path, claim_.line) for claim_ in report.claims] == [("tests/test_thing.py", 4)]
        assert (not report.ok) and (report.skipped is None)

    def test_a_section_that_names_no_path_keeps_the_later_files_aligned(self):
        """#398 round 10 S0 (all three lanes): a path-less section must still advance the walkers once.

        A mode-only change, a binary file, or a "diff --git" quoted inside a
        commit message opens a section that names no path. When the enumerator
        yielded nothing for it while the walker advanced once, every later file
        shifted by one, the witness read the same shifted list, and a new
        unanchored claim in the second file was skipped where master refused.
        Sections are now the unit: one per file, whatever they name.
        MUT:398-pathless-section -- making iter_diff_files skip a (None, None) section reds this test.
        """
        NL = chr(10)
        claim = NL.join(["diff --git tests/test_x.py tests/test_x.py", "--- tests/test_x.py", "+++ tests/test_x.py", "@@ -1,0 +1,1 @@", "+# measured: this catches it", ""])
        binary_first = NL.join(["diff --git assets/logo.bin assets/logo.bin", "Binary files a/assets/logo.bin and b/assets/logo.bin differ", ""]) + claim
        mode_first = NL.join(["diff --git assets/logo.bin assets/logo.bin", "old mode 100644", "new mode 100755", ""]) + claim
        quoted_in_message = NL.join(["From 0000 Mon Sep 17 00:00:00 2001", "Subject: parser", "", "diff --git is how git writes a header.", "---", " tests/test_x.py | 1 +", "", ""]) + claim

        for name, diff in (("binary", binary_first), ("mode-only", mode_first), ("quoted-in-message", quoted_in_message)):
            assert (None, None) in list(comment_gate.iter_diff_files(diff)), name
            assert None not in comment_gate._diff_new_paths(diff), name
            report = comment_gate.check_diff(diff)
            assert [(claim_.path, claim_.line) for claim_ in report.claims] == [("tests/test_x.py", 1)], (name, [c.path for c in report.claims])
            assert (not report.ok) and (report.skipped is None), name

    def test_a_label_only_diff_without_diff_git_lines_is_judged(self):
        """#398 round 10 S1: GNU diff -ruN writes no diff --git lines at all; its --- / +++ labels are the only headers.

        The bare --- arm opened a section only while no hunk was live, so the
        first file's @@ closed the door and every later file was judged as the
        first one. A label-only diff is now cut at every top-level --- label.
        MUT:398-gnu-labels -- gating the bare --- arm on not-in-a-hunk reds this test.
        """
        NL = chr(10)
        two_files = NL.join(["--- old/docs/a.md", "+++ new/docs/a.md", "@@ -1 +1 @@", "-a", "+b", "--- old/tests/test_x.py", "+++ new/tests/test_x.py", "@@ -1,0 +1,1 @@", "+# measured: this catches it", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(two_files)] == ["new/docs/a.md", "new/tests/test_x.py"]
        report = comment_gate.check_diff(two_files)
        assert [(claim_.path, claim_.line) for claim_ in report.claims] == [("new/tests/test_x.py", 1)]

    def test_a_content_free_copy_names_its_path(self):
        """#398 round 9 S2: copy from / copy to are read like rename from / rename to, and the arm had no pin.

        A 100% copy has no hunks, so its paths are spelled only on those two
        lines. Deleting the arm left the whole suite green while the path of a
        copy into a " b/" directory became its bare leaf.
        MUT:398-copy-lines -- dropping the copy from/to arms makes the path README.md and reds the test.
        """
        NL = chr(10)
        copied = NL.join(["diff --git a/src/fixture_thing.ts b/tests/my b/COPY.md", "similarity index 100%", "copy from src/fixture_thing.ts", "copy to tests/my b/COPY.md", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(copied)] == ["tests/my b/COPY.md"]
        assert comment_gate._diff_new_paths(copied) == ["tests/my b/COPY.md"]

    def test_a_content_free_rename_names_its_path(self):
        """#398 round 6 S2: a 100% rename has no ---/+++ lines, so git spells its paths on rename from/to.

        Without those lines the diff --git fallback split the bare new word at
        its rightmost " b/" and the merge chain announced "no test-file
        changes" over a diff that moved a test file into a path containing
        " b/". Each rename line names exactly one path and is unambiguous.
        MUT:398-rename-lines -- dropping the rename from/to arms makes the path README.md and reds the test.
        """
        NL = chr(10)
        pure = NL.join(["diff --git a/src/fixture_thing.ts b/tests/my b/README.md", "similarity index 100%", "rename from src/fixture_thing.ts", "rename to tests/my b/README.md", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(pure)] == ["tests/my b/README.md"]
        assert comment_gate._diff_new_paths(pure) == ["tests/my b/README.md"]
        with_hunks = NL.join(["diff --git a/tests/old name.py b/tests/my b/new_test.py", "similarity index 95%", "rename from tests/old name.py", "rename to tests/my b/new_test.py", "--- a/tests/old name.py", "+++ b/tests/my b/new_test.py", "@@ -1,0 +1,1 @@", "+# measured: this catches it", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(with_hunks)] == ["tests/my b/new_test.py"]
        report = comment_gate.check_diff(with_hunks)
        assert [(claim.path, claim.line) for claim in report.claims] == [("tests/my b/new_test.py", 1)]

    def test_an_unprefixed_diff_is_still_judged(self):
        """#398 round 7 S0: git can spell a diff without a/ b/ prefixes, and every reader must agree on where a file starts.

        Under diff.noprefix / --no-prefix the diff --git line is unparseable,
        so the enumerator fell back to the ---/+++ labels and found the file
        while the walker — deciding "a new file" by the diff --git line alone —
        found none. The added comment line landed on no path, both roads
        reported zero, and a master REFUSAL became a skip. One shared
        predicate now decides, so the two cannot disagree.
        MUT:398-shared-boundary -- making the walker test only the diff --git line again turns this into a skip and reds the test.
        """
        NL = chr(10)
        unprefixed = NL.join(["diff --git tests/a_test.py tests/a_test.py", "--- tests/a_test.py", "+++ tests/a_test.py", "@@ -1,0 +2 @@ def test_a():", "+    # measured: this catches the clamp", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(unprefixed)] == ["tests/a_test.py"]
        report = comment_gate.check_diff(unprefixed)
        assert (report.scanned_lines, len(report.claims)) == (1, 1), (report.scanned_lines, [c.path for c in report.claims])
        assert (not report.ok) and (report.skipped is None)
        assert comment_gate._recount_added_comment_lines(unprefixed) == 1

    def test_a_hunk_line_shaped_like_a_header_is_not_a_header(self):
        """#398 round 5 S0: inside a hunk every line is content, prefixed by one character.

        A removed line whose text starts with two dashes arrives as --- and an
        added line whose text starts with two pluses arrives as +++. Reading
        those as file headers is reachable on real git output (measured: a
        deleted "--- measured: this catches it" row), and it made the merge
        chain find no test file while master refused a new unanchored claim.
        MUT:398-hunk-state -- dropping the hunk break in _section_paths makes both assertions fail.
        """
        NL = chr(10)
        plus_shaped = NL.join(["diff --git a/tests/x.test.ts b/tests/x.test.ts", "index 1..2 100644", "--- a/tests/x.test.ts", "+++ b/tests/x.test.ts", "@@ -1 +1,3 @@", " expect(1).toBe(1);", "+++ shifted marker", "+// measured: a new unanchored claim", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(plus_shaped)] == ["tests/x.test.ts"]
        report = comment_gate.check_diff(plus_shaped)
        assert [(claim.path, claim.line) for claim in report.claims] == [("tests/x.test.ts", 3)]
        minus_shaped = NL.join(["diff --git a/tests/y_test.sql b/tests/y_test.sql", "deleted file mode 100644", "--- a/tests/y_test.sql", "+++ /dev/null", "@@ -1,2 +0,0 @@", "--- measured: this catches it", "-select 1;", ""])
        assert [new for _old, new in comment_gate.iter_diff_files(minus_shaped)] == ["tests/y_test.sql"]

    def test_a_deletion_never_surfaces_dev_null_as_a_path(self):
        """#398 round 4 S3: --- /dev/null and +++ /dev/null are markers, not paths.

        MUT:398-dev-null -- dropping the /dev/null fold in _section_paths makes the first assertion contain /dev/null and reds the test.
        """
        gone = _diff(_hunk("-// measured: this catches it" + chr(10), start = 1, count = 0, old_count = 1)).replace("+++ b/a.test.ts", "+++ /dev/null")
        assert comment_gate._diff_new_paths(gone) == ["a.test.ts"]
        assert [new for _old, new in comment_gate.iter_diff_files(gone)] == ["a.test.ts"]

    def test_a_bare_header_path_still_parses(self):
        # The spelling every repository uses for an ASCII path, unchanged.
        assert comment_gate._header_paths("diff --git a/tests/x.test.ts b/tests/x.test.ts") == ("tests/x.test.ts", "tests/x.test.ts")
        assert comment_gate._header_paths("diff --git a/x b/y") == ("x", "y")

class test_window:
    """The anchor window is ±10 lines, measured in file lines."""

    def test_anchor_at_the_window_edge_binds(self):
        # The claim is block index 0; NINE lines of code follow it, so the anchor
        # sits at block index 10 — exactly ANCHOR_WINDOW away, still binding.
        filler = "\n".join(["+" + line for line in ["expect(0).toBe(0);"] * 9])
        diff = _add_claim_diff("// catches the reload") + filler + "\n+// MUT: edge-anchor\n"
        assert comment_gate.ANCHOR_WINDOW == 10
        assert comment_gate.check_diff(diff).claims == ()

    def test_anchor_beyond_the_window_does_not_bind(self):
        # One line further (block index 11, eleven lines away) must NOT bind.
        filler = "\n".join(["+" + line for line in ["expect(0).toBe(0);"] * 10])
        diff = _add_claim_diff("// catches the reload") + filler + "\n+// MUT: too-far\n"
        assert len(comment_gate.check_diff(diff).claims) == 1

    def test_a_bare_directive_suppresses_nothing(self):
        """Round 5: `comment-gate-ok:` with no argument is a silent pass.

        The escape hatch must carry a reason — the same argument standard the
        PR-body waiver is held to — or it is a mute button on the gate.
        """
        diff = _single_hunk("+// measured: this catches it comment-gate-ok:\n", count = 1)
        report = comment_gate.check_diff(diff)
        assert len(report.claims) == 1
        assert any("comment-gate-ok with a thin reason" in term for term in report.claims[0].terms)

    def test_the_thin_reason_marker_reaches_the_report(self):
        """Round 6: the marker lived only in `claim.terms`, which no report renders."""
        diff = _single_hunk("+// measured: this catches it comment-gate-ok:\n", count = 1)
        claim = comment_gate.check_diff(diff).claims[0]
        assert "comment-gate-ok with a thin reason" in claim.render()

    def test_a_zero_width_directive_reason_suppresses_nothing(self):
        diff = _single_hunk("+// measured: this catches it comment-gate-ok: " + ("\u200b" * 25) + "\n", count = 1)
        assert len(comment_gate.check_diff(diff).claims) == 1

    def test_a_short_directive_reason_suppresses_nothing(self):
        diff = _single_hunk("+// measured: this catches it comment-gate-ok: flaky\n", count = 1)
        assert len(comment_gate.check_diff(diff).claims) == 1

    def test_directive_suppresses_one_line(self):
        diff = "diff --git a/a.test.ts b/a.test.ts\n" "--- a/a.test.ts\n" "+++ b/a.test.ts\n" "@@ -1,0 +1,2 @@\n" "+// measured on this node only — comment-gate-ok: a toolchain quirk, not a seam\n" "+expect(1).toBe(1);\n"
        report = comment_gate.check_diff(diff)
        assert report.claims == ()
        assert report.hits == 1

class test_negative_controls:
    """The three controls the design document requires, mechanically."""

    def test_positive_corpus_file_lane_hits_match_the_design(self):
        # The design document measured 27 vocabulary hits across the four
        # files. The scanner measures 38 *comment-line* hits on these exact
        # bytes — the difference is counting rule, not disagreement: the
        # document's 27 is its own narrower word list. Pinned so a silent
        # change in either direction is a red.
        total = 0
        per_file = {}

        for name in CORPUS:
            claims, hits = comment_gate.scan_file(name, _fixture(name))
            per_file[name] = hits
            total += hits
            assert len(claims) == hits  # nothing in the corpus carries an anchor

        assert per_file == {"useHighlight.coldPath.test.ts": 6, "useHighlight.hostSurface.test.ts": 14, "qrHostSurface.test.ts": 9, "scene3dHostSurface.test.ts": 9}
        assert total == CORPUS_HITS

    def test_positive_corpus_diff_lane_passes_with_a_mutation_table(self):
        """The real corpus, as a diff, anchored the way a maintainer would.

        The corpus pins carry no `MUT:` id and no table row — probe ids live in
        their PR bodies, not in the files — so the gate refuses them VERBATIM
        (next test). This case inserts one mutation-table marker (a reference
        plus a row, the third anchor form the design names) immediately before
        every claim. A correction pass on a merged file is exactly that edit, so
        the control is the real workflow rather than a synthetic positive: every
        claim then sits one line from its own anchor, the gate passes, and the
        vocabulary count is unchanged at CORPUS_HITS.
        """
        tables = 0
        diff = ""

        for name in CORPUS:
            out: list[str] = []

            for line in _fixture(name).splitlines():
                if (comment_gate.comment_body(line) is not None) and comment_gate.behaviour_terms(line):
                    tables += 1
                    out.extend(_TABLE_ANCHOR)

                out.append(line)

            header = f"diff --git a/{name} b/{name}\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(out)} @@"
            diff += header + "\n" + "\n".join(("+" + line) for line in out) + "\n"

        report = comment_gate.check_diff(diff)
        assert tables >= CORPUS_HITS, tables
        assert report.claims == (), [claim.render() for claim in report.claims]
        assert report.hits == CORPUS_HITS

    def test_negative_corpus_verbatim_is_refused(self):
        """Negative control #1 applied honestly: the corpus as-is does not pass."""
        diff = "".join(_as_added_diff(name) for name in CORPUS)
        report = comment_gate.check_diff(diff)
        assert len(report.claims) == CORPUS_HITS
        assert report.problems

    def test_negative_vite_ignore_claim_is_refused(self):
        """Negative control #2: the #1482 sentence, mutation name stripped."""
        diff = _add_claim_diff("// " + VITE_IGNORE_CLAIM, path = "packages/vue/src/useHighlight.hostSurface.test.ts")
        # `@vite-ignore` alone does not hit the vocabulary; the sentence does
        # in its full form, which is what the corpus carries.
        full = "diff --git a/p.test.ts b/p.test.ts\n--- a/p.test.ts\n+++ b/p.test.ts\n@@ -1,0 +1,4 @@\n+// Measured: a `/* @vite-ignore */` here did NOT actually break `vi.mock`\n+// under this Vite/vitest, so the reason to omit it is generality.\n+expect(1).toBe(1);\n"
        report = comment_gate.check_diff(full)
        assert [claim.line for claim in report.claims] == [1]
        assert report.problems
        assert comment_gate.check_diff(diff).scanned_lines == 1

    def test_negative_vite_ignore_claim_passes_when_anchored(self):
        full = "diff --git a/p.test.ts b/p.test.ts\n" "--- a/p.test.ts\n" "+++ b/p.test.ts\n" "@@ -1,0 +1,4 @@\n" "+// Measured: a `/* @vite-ignore */` here did NOT actually break `vi.mock`\n" "+// under this Vite/vitest, so the reason to omit it is generality.\n" "+// MUT: vite-ignore-removed\n" "+expect(1).toBe(1);\n"
        assert comment_gate.check_diff(full).claims == ()

    def test_zero_candidate_lines_refuses(self, monkeypatch):
        """Negative control #3a, in its #371 form: a zero scan over a diff that HAS a comment line must not read as green.

        The control used to refuse every zero scan. A diff that adds no comment
        line of its own is a legitimate skip now (next test), so the negative is
        the DISAGREEMENT: the walker reports zero while an independent re-count
        of the same diff finds the comment. `scan_diff` is stubbed to stand in
        for a broken extractor — the one honest way to make the walker wrong
        from outside.
        MUT:371-recount -- deleting the re-count from check_diff turns this into a skip and reds the test.
        """
        monkeypatch.setattr(comment_gate, "scan_diff", lambda diff, contents = None: ([], 0, 0, []))
        report = comment_gate.check_diff(_add_claim_diff("// measured: this catches it"))
        assert report.scanned_lines == 0
        assert report.skipped is None
        assert report.problems and not report.ok
        assert any(("independent re-count" in problem) and ("finds 1 added" in problem) for problem in report.problems), report.problems

    def test_zero_candidate_lines_with_an_agreeing_recount_skip(self):
        """The old input of control #3a with its #371 verdict: nothing added, so nothing to judge — said out loud, with the re-count as the witness."""
        report = comment_gate.check_diff("diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1,0 +1,1 @@\n+const x = 1;\n")
        assert report.scanned_lines == 0
        assert report.problems == ()
        assert report.ok
        assert report.skipped, report.skipped

    def test_zero_vocabulary_hits_refuses(self):
        """Negative control #3b: no claim at all is a suspicious scan, not a pass."""
        report = comment_gate.check_diff("diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n@@ -1,0 +1,1 @@\n+// a neutral comment\n")
        assert report.scanned_lines == 1
        assert report.hits == 0
        assert report.problems
        assert not report.ok

class test_cli:
    """The command line: exit codes, ``--diff``, and the zero-input lane."""

    def test_anchored_file_passes(self, tmp_path, capsys):
        target = tmp_path / "a.test.ts"
        target.write_text("// measured: this catches it\n// MUT: guard-dropped\nexpect(1).toBe(1);\n", encoding = "utf-8")
        assert comment_gate.main(["--file", str(target), "--quiet"]) == 0
        capsys.readouterr()

    def test_claim_file_refused(self, tmp_path, capsys):
        target = tmp_path / "a.test.ts"
        target.write_text("// measured: this catches it\n", encoding = "utf-8")
        assert comment_gate.main(["--file", str(target)]) == 1
        captured = capsys.readouterr()
        assert "behaviour claim" in captured.err

    def test_empty_file_refused(self, tmp_path, capsys):
        target = tmp_path / "a.test.ts"
        target.write_text("expect(1).toBe(1);\n", encoding = "utf-8")
        assert comment_gate.main(["--file", str(target)]) == 1
        capsys.readouterr()

    def test_non_test_file_refused(self, tmp_path, capsys):
        target = tmp_path / "a.ts"
        target.write_text("// measured\n", encoding = "utf-8")
        assert comment_gate.main(["--file", str(target)]) == 1
        assert "not a test file" in capsys.readouterr().err

    def test_diff_file_lane(self, tmp_path, capsys):
        diff = tmp_path / "p.diff"
        diff.write_text(_add_claim_diff("// catches it"), encoding = "utf-8")
        assert comment_gate.main(["--diff", str(diff)]) == 1
        capsys.readouterr()

    def test_base_and_range_are_exclusive(self, capsys):
        # argparse owns the mutual exclusion and exits 2 (usage error) before
        # any git call happens.
        with pytest.raises(SystemExit) as excinfo:
            comment_gate.main(["--base", "origin/master", "--range", "a..b"])

        assert excinfo.value.code == 2
        capsys.readouterr()

def _git(repo: Path, *args: str) -> str:
    # The workspace's global hooks reject commits outside a registered checkout,
    # so the sandbox repository clears them explicitly (`-c core.hooksPath=`).
    return subprocess.run(["git", "-c", "core.hooksPath=", *args], cwd = repo, capture_output = True, text = True, check = True).stdout

class test_git_lane:
    """The default lane reads ``git diff`` — pinned end to end on a real repository."""

    def test_staged_claim_is_caught(self, tmp_path, capsys):
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "master")
        _git(repo, "config", "user.email", "selftest@example.invalid")
        _git(repo, "config", "user.name", "selftest")
        (repo / "a.test.ts").write_text("expect(1).toBe(1);\n", encoding = "utf-8")
        _git(repo, "add", "a.test.ts")
        _git(repo, "commit", "-qm", "base")
        (repo / "a.test.ts").write_text("// measured: it catches the reload\nexpect(1).toBe(1);\n", encoding = "utf-8")
        _git(repo, "add", "a.test.ts")
        assert comment_gate.main(["--staged", "--git-root", str(repo)]) == 1
        captured = capsys.readouterr()
        assert "a.test.ts:1" in captured.out

    def test_staged_anchored_claim_passes(self, tmp_path, capsys):
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "master")
        _git(repo, "config", "user.email", "selftest@example.invalid")
        _git(repo, "config", "user.name", "selftest")
        (repo / "a.test.ts").write_text("expect(1).toBe(1);\n", encoding = "utf-8")
        _git(repo, "add", "a.test.ts")
        _git(repo, "commit", "-qm", "base")
        (repo / "a.test.ts").write_text("// measured: it catches the reload\n// mutate: reload-dropped\nexpect(1).toBe(1);\n", encoding = "utf-8")
        _git(repo, "add", "a.test.ts")
        assert comment_gate.main(["--staged", "--git-root", str(repo), "--quiet"]) == 0
        capsys.readouterr()

    def test_unreadable_diff_fails_closed(self, tmp_path, capsys):
        # No git repository at all: refuse with the usage code rather than
        # reporting "nothing found, therefore green".
        empty = tmp_path / "not-a-repo"
        empty.mkdir()
        assert comment_gate.main(["--staged", "--git-root", str(empty)]) == 2
        assert "refusing" in capsys.readouterr().err

    def test_missing_diff_file_fails_closed(self, tmp_path, capsys):
        assert comment_gate.main(["--diff", str(tmp_path / "nope.diff")]) == 2
        capsys.readouterr()

class test_repo_self_proof:
    """A last cheap guard: the module's own CLI is reachable and its help is real."""

    def test_help_exits_zero(self, capsys):
        with pytest.raises(SystemExit) as excinfo:
            comment_gate.main(["--help"])

        assert excinfo.value.code == 0
        assert "lint-comments" in capsys.readouterr().out

    def test_module_importable_from_the_checkout(self):
        assert Path(sys.modules["celestia_devtools.lint.comment_gate"].__file__).is_file()

def _hunk(body: str, *, start: int = 1, count: int = 1, old_count: int = 0) -> str:
    """A hunk whose body is written literally (``+``/``-``/space prefixed)."""
    return f"@@ -{start},{old_count} +{start},{count} @@\n" + body

def _diff(*hunks: str) -> str:
    """A one-file diff built from already-built hunks."""
    return "diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n" + "".join(hunks)

def _single_hunk(body: str, *, start: int = 1, count: int = 1, old_count: int = 0) -> str:
    """One-hunk diff: the shape every simple regression uses."""
    return _diff(_hunk(body, start = start, count = count, old_count = old_count))

class test_round2_geometry:
    """Regressions from the independent review round — all four were real.

    Each test constructs the exact diff that failed, so the fix cannot silently
    regress: the assertions are about FILE-line distance, which is the property
    the design names ("上下 10 行内"), not about patch-line arithmetic.
    """

    def test_anchor_beyond_the_window_does_not_bind_across_a_hunk(self):
        # Review round 2: the gap was measured as `start - new_line`, a count of
        # PATCH lines. A hunk declared as one line but carrying ten made a
        # sixteen-file-line gap look like two, and the anchor bound.
        # The claim is file line 1; nine expects follow (2..10); the LAST line
        # of the next hunk is at 17, i.e. SIXTEEN lines below the claim — the
        # distance the pre-round-2 code wrongly bound as "two".
        body = "\n".join(["+expect(0).toBe(0);"] * 9)
        diff = "diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n" "@@ -1,0 +1,1 @@\n+// measured: this catches it\n" + body + "\n@@ -3,0 +17,1 @@\n+// MUT: far\n"
        report = comment_gate.check_diff(diff)
        assert [claim.line for claim in report.claims] == [1]

    def test_declared_body_smaller_than_actual_does_not_shorten_the_window(self):
        # Same defect, opposite direction: the hunk's declared body ignores how
        # many lines it actually carries.
        claim = _hunk("+// measured: this catches it\n", count = 6)
        filler = "\n".join(["+expect(0);"] * 5)
        anchor = _hunk("+// MUT: far\n", start = 20)
        diff = _diff(claim + filler + "\n" + anchor)
        assert [claim.line for claim in comment_gate.check_diff(diff).claims] == [1]

    def test_a_backwards_hunk_is_not_spliced_onto_the_previous_section(self):
        # A non-monotonic hunk start is a concatenation, not a continuation.
        first = _hunk("+expect(1).toBe(1);\n+expect(2).toBe(2);\n", start = 20, count = 2)
        second = _hunk("+// MUT: early\n")
        third = _hunk("+// measured: this catches it\n+expect(3);\n", start = 30, count = 2)
        diff = _diff(first, second, third)
        assert [claim.line for claim in comment_gate.check_diff(diff).claims] == [30]

    def test_a_content_line_that_starts_with_a_plus_is_not_a_comment(self):
        # Git emits content `+// x` as the hunk line `++// x`. The scanner must
        # read that as the FILE line `+// x` — which is not a comment — instead
        # of treating `// x` as one. The old round-2 fixture (`+++hello`) never
        # exercised this: `"+++hello".startswith("+++ ")` is False, and the
        # round-3 review caught the resulting inert test.
        diff = _single_hunk("++// measured: this pin catches it\n", count = 1)
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 0
        assert report.claims == ()

    def test_the_line_after_a_plus_content_line_is_still_seen(self):
        # The same diff, plus a REAL comment claim on the next line: the first
        # line must not swallow the second, and the claim must be reported at
        # the FILE line (2), not at the patch offset.
        diff = _single_hunk("++// measured: this pin catches it\n+// measured: the real claim\n", count = 2)
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 1
        assert [claim.line for claim in report.claims] == [2]

    def test_an_added_content_line_may_start_with_a_minus(self):
        diff = "diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n" "@@ -1,0 +1,2 @@\n+--keep this\n+// measured: this pin catches it\n"
        assert [claim.line for claim in comment_gate.check_diff(diff).claims] == [2]

    def test_file_line_numbers_survive_removals_and_context(self):
        # Removals do not advance the NEW file; context does. A claim after a
        # 3-line removal and a 2-line context must report its true file line.
        diff = _single_hunk("-a\n-b\n-c\n expect(1);\n expect(2);\n-x\n+// measured: this catches it\n+y\n", count = 8, old_count = 6)
        report = comment_gate.check_diff(diff)
        assert [claim.line for claim in report.claims] == [3]

    def test_anchor_inside_the_window_binds(self):
        # The mirror of the round-2 fix: a window that is too NARROW would red
        # every anchored claim, so the same geometry is pinned from both sides.
        body = "\n".join(["+expect(0).toBe(0);"] * 9)
        diff = "diff --git a/a.test.ts b/a.test.ts\n--- a/a.test.ts\n+++ b/a.test.ts\n" "@@ -1,0 +1,1 @@\n+// measured: this catches it\n" + body + "\n@@ -11,0 +11,1 @@\n+// MUT: near\n"
        assert comment_gate.check_diff(diff).claims == ()

def _py_diff(body: str, *, count: int, start: int = 1) -> str:
    """A one-hunk diff of a Python test module (``tests/test_x.py``)."""
    return f"diff --git a/tests/test_x.py b/tests/test_x.py\n--- a/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -{start},0 +{start},{count} @@\n" + body

def _two_hunks(first: str, first_count: int, second_start: int, second: str, second_count: int) -> str:
    """One Python file, two hunks — where a block can open in one and close in the other."""
    return f"diff --git a/tests/test_x.py b/tests/test_x.py\n--- a/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -1,0 +1,{first_count} @@\n{first}@@ -{second_start},0 +{second_start},{second_count} @@\n{second}"

class test_docstrings:
    """Python docstrings are comment text, and the state that decides that lives in the FILE.

    Measured twice on the real chain, and the second measurement is why this
    class has this shape.

    #310 taught the walker to mark a docstring continuation with its own
    sentinel, but it advanced the block state over HUNK lines only. A patch
    shows the lines it changed, so a ``\"\"\"`` that CLOSES a docstring reads as
    one that OPENS it whenever the closing line is a line the walker never fed
    it — and every following line is then judged as prose. hikari's
    artifact-retire branch (``a7c20c3b`` against ``master``) is the standing corpus: its
    ``packages/wasm/component_descriptor_test.py`` opened a docstring in hunk 1
    and closed it in hunk 2 (``+start=42``), so hunk 3 (``+start=363``) ran with
    the state open and its code lines were prefixed as comment text. The
    direction is what makes this urgent: a CODE line read as a comment can be
    refused as an anchorless claim, so the gate fails OPEN on code it should
    ignore.

    #310's own three tests drove ``check_diff`` and were green — they were
    green because the one state they exercised (a block that opens and closes
    inside a single hunk) is exactly the case where hunk-local tracking happens
    to be right. None of them crossed a hunk boundary, which is the defect.
    """

    def test_a_docstring_claim_is_reported(self):
        diff = "diff --git a/tests/test_x.py b/tests/test_x.py\n" "--- a/tests/test_x.py\n" "+++ b/tests/test_x.py\n" "@@ -1,0 +1,3 @@\n" '+        """The shape that distinguishes the two.\n' "+\n" "+        Reverting the filter reds this test.\n" '+        """\n'
        report = comment_gate.check_diff(diff)
        assert len(report.claims) == 1
        assert report.claims[0].line == 3
        assert report.claims[0].render() == "tests/test_x.py:3: Reverting the filter reds this test."

    def test_a_docstring_claim_with_an_anchor_passes(self):
        diff = "diff --git a/tests/test_x.py b/tests/test_x.py\n" "--- a/tests/test_x.py\n" "+++ b/tests/test_x.py\n" "@@ -1,0 +1,4 @@\n" '+        """The shape.\n' "+        Reverting the filter reds this test.\n" "+        MUT: header-filter-removed\n" '+        """\n'
        assert comment_gate.check_diff(diff).claims == ()

    def test_a_single_line_docstring_does_not_leak_state(self):
        # One-line docstrings open and close; the following code must not be
        # read as prose.
        diff = _py_diff('+        """One line."""\n+        assert 1 == 1\n+        expect_that_never_reds_alone()\n', count = 3)
        report = comment_gate.check_diff(diff)
        assert report.scanned_lines == 1
        assert report.claims == ()

    def test_an_unclosed_docstring_refuses_instead_of_marking_code_as_prose(self):
        """A block that never closes is refused, not read as prose to EOF.
        MUT: unclosed-docstring-refusal -- deleting the never-closed refusal in docstring_span reds this test, the never-closed note list comes back empty.

        An unterminated triple quote leaves the block open forever, so every
        line after it reads as prose - including ``x = "never"`` inside a
        function body, which the gate then refuses as an anchorless claim.
        Either half of that is a wrong answer: the line is code, and the honest
        verdict is that this gate cannot classify anything after the opener.
        MUT: unclosed-docstring-refusal -- deleting the never-closed refusal in docstring_span reds this test, the note list goes empty.
        Measured with the refusal removed: scanned=1, hits=0, claims=0 and no
        note (the payload line vanishes into "zero vocabulary hits"). With it:
        scanned=4, hits=1, claims=1 at line 4, plus the never-closed note.
        """
        quote = '"' * 3
        diff = _py_diff("+" + quote + "Header.\n+    prose\n+def f():\n+    x = \"never\"\n", count = 4)
        claims, hits, scanned, notes = comment_gate.scan_diff(diff)
        assert (scanned, hits) == (4, 1), (scanned, hits, claims)
        assert [claim.render() for claim in claims] == ['tests/test_x.py:4: x = "never"'], claims
        assert any("never closed" in note for note in notes), notes

    def test_a_hunk_only_diff_with_a_closed_block_still_judges_claims(self):
        """The other direction: refusing must not become "refuse everything".

        A one-hunk diff whose docstring opens and closes inside the hunk needs
        no more input at all — the state is complete without it. This is the
        control that keeps the new refusal from swallowing every Python diff.
        """
        diff = _py_diff('+"""One hunk, self-contained.\n+    and this one reds\n+"""\n', count = 3)
        report = comment_gate.check_diff(diff)
        assert [claim.line for claim in report.claims] == [2]

#: A throwaway repository whose two commits the gate reads with real ``git``.
#:
#: Every line number in the cases below comes from ``git diff`` — none is
#: written down here. The shape being pinned lives in the FILES (where a
#: docstring opens and closes), and the patch is whatever git says it is, which
#: is the only form that can tell "reads the file" from "walks the hunks".
def _repo_with_change(tmp_path: Path, before: str, after: str, *, path: str = "tests/test_x.py") -> tuple[Path, str]:
    """Commit ``before``, then ``after``; return ``(repo, diff of the two)``.

    ``core.hooksPath`` is pinned empty: a throwaway repository under ``/tmp`` is
    still inside the workspace's hook scope, and the commit is not what these
    cases are about.
    """
    repo = tmp_path / "repo"
    module = repo / path
    module.parent.mkdir(parents = True, exist_ok = True)
    base = subprocess.run(["git", "-C", str(repo), "init", "-q"], capture_output = True, text = True)

    if base.returncode != 0:
        pytest.skip(f"git init unavailable: {base.stderr.strip()}")

    for key, value in (("core.hooksPath", "/dev/null"), ("user.email", "gate@example.invalid"), ("user.name", "gate")):
        subprocess.run(["git", "-C", str(repo), "config", key, value], check = True, capture_output = True)

    for text, message in ((before, "base"), (after, "change")):
        module.write_text(text, encoding = "utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", message], check = True, capture_output = True)

    diff = subprocess.run(["git", "-C", str(repo), "diff", "-U0", "--no-color", "HEAD~1", "HEAD"], check = True, capture_output = True, encoding = "utf-8").stdout

    return repo, diff

#: A module docstring, a function, a run of constants the patch never needs to
#: show, and then the one comment it changes. The text is assembled from parts
#: rather than written as one literal so this module's own source does not
#: itself contain a Python file whose docstrings a reader would have to count:
#: the cases read the hunk header out of the diff git produced.
_CONSTANTS = "\n".join(f"LINE_{index:02d} = {index}" for index in range(1, 21))

def _module_docstring_file() -> str:
    """The fixture file text: one element per line."""
    parts = ['"""Module docstring."""', "", "import os", "", "", "def helper(name: str) -> str:", '    """Return the name."""', "    return name", "", "", _CONSTANTS, "", "", "def test_the_behaviour():", "    # MUT:helper-returns-name -- dropping the return leaves the helper None", '    assert helper("x") == "x"']

    return "\n".join(parts) + "\n"

def test_the_new_side_revision_is_taken_from_the_lane_that_names_it(tmp_path):
    """`--range A..B` must read B's text, not HEAD's.

    The walker computes the docstring state from the NEW side, so a wrong
    revision is worse than none: it certifies a classification taken from
    another commit. `--staged` describes the index (no commit); a range names
    its own NEW side; `--base` describes HEAD.
    """
    repo, _diff = _repo_with_change(tmp_path, '"""A."""\n', '"""B."""\n')

    def lane(**overrides):
        options = {"git_root": str(repo), "base": None, "range": None}
        options.update(overrides)

        return argparse.Namespace(**options)

    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check = True, capture_output = True, encoding = "utf-8").stdout.strip()
    parent = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD~1"], check = True, capture_output = True, encoding = "utf-8").stdout.strip()
    assert comment_gate._git_revision(lane(range = "HEAD~1..HEAD"), staged = False) == head
    assert comment_gate._git_revision(lane(range = f"{parent}...{head}"), staged = False) == head
    assert comment_gate._git_revision(lane(base = "origin/master"), staged = False) == head
    assert comment_gate._git_revision(lane(), staged = True) is None
    assert comment_gate._git_revision(lane(range = "HEAD..no-such-rev"), staged = False) is None

def test_a_range_reads_its_own_new_side_which_head_cannot_stand_in_for(tmp_path):
    """Reading HEAD's text for `--range A..B` produces a refusal the range does not have.
    MUT: head-text-never-closed-refusal -- deleting the never-closed refusal in docstring_span reds this test, the HEAD-text half of the pair loses its refusal.

    The range's NEW side closes its docstring; HEAD (a later commit) leaves one
    open before the same region. Certified against HEAD, the gate reports "the
    docstring ... is never closed" for a diff whose own text has no such thing —
    a refusal about a commit the caller never asked about.

    Measured: the range's own side gives scanned=0 and no docstring note;
    HEAD's text gives a never-closed note. That is why the revision is taken
    from the lane (`--range` -> B, `--base` -> HEAD, `--staged` -> none).
    MUT: revision-reads-the-lane -- making _git_revision ignore --range and resolve HEAD reds test_the_new_side_revision_is_taken_from_the_lane_that_names_it.
    """
    closed = '"""Header.\nprose line.\n"""\n\n\ndef f():\n    # Reverting this reds the suite\n    return 1\n'
    opened = '"""Header.\n\n"""\n\nDOC = """opens and stays open\n\ndef f():\n    # Reverting this reds the suite\n    return 3\n'
    repo = tmp_path / "repo"
    module = repo / "tests" / "test_x.py"
    module.parent.mkdir(parents = True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check = True, capture_output = True)

    for key, value in (("core.hooksPath", "/dev/null"), ("user.email", "gate@example.invalid"), ("user.name", "gate")):
        subprocess.run(["git", "-C", str(repo), "config", key, value], check = True, capture_output = True)

    for text, message in ((closed, "base"), (closed.replace("return 1", "return 2"), "range-new-side"), (opened, "head")):
        module.write_text(text, encoding = "utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", message], check = True, capture_output = True)

    def revspec(spec: str) -> str:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", spec], check = True, capture_output = True, encoding = "utf-8").stdout.strip()

    diff = subprocess.run(["git", "-C", str(repo), "diff", "-U0", "--no-color", "HEAD~2..HEAD~1"], check = True, capture_output = True, encoding = "utf-8").stdout
    from_range = comment_gate.check_diff(diff, root = repo, rev = revspec("HEAD~1"))
    from_head = comment_gate.check_diff(diff, root = repo, rev = revspec("HEAD"))
    assert not any("never closed" in problem for problem in from_range.problems), from_range.problems
    assert any("never closed" in problem for problem in from_head.problems), from_head.problems

def test_a_claim_never_carries_the_walkers_own_markers():
    """A report line must be readable: the internal sentinels never reach it.
    MUT: claim-text-strips-sentinels -- deleting either removeprefix in _claim_text reds this test, a sentinel reaches the rendered line.

    The walker marks a context line with ``CONTEXT_MARK`` (NUL) and a prose line
    with ``DOC_CONTINUATION`` (SOH); a docstring continuation inside a context
    run carries BOTH, in that order. ``claim.text`` is what a reader sees through
    ``render()``, so a raw control character there is unreadable in a terminal
    and invisible in a log. Measured before the fix: ``tests/x.py:2: \x00...``.
    The line below is deliberately built to carry both markers, so deleting
    MUT: claim-text-strips-sentinels -- deleting either removeprefix in _claim_text reds this test, the double-marked line keeps a control character.
    either strip reds this case (the round-2 mutation that stripped only the
    doc marker SURVIVED the whole file — this is what pins it).
    """
    marked = comment_gate.CONTEXT_MARK + comment_gate.DOC_CONTINUATION + "Reverting the filter reds this test."
    diff = "diff --git a/tests/test_x.py b/tests/test_x.py\n--- a/tests/test_x.py\n+++ b/tests/test_x.py\n" "@@ -1,4 +1,4 @@\n" ' """Header.\n' " Reverting the filter reds this test.\n" ' """\n' " x = 1\n"
    claims, _hits, _scanned, _notes = comment_gate.scan_diff(diff)
    assert [entry.line for entry in claims] == [2], claims
    control = [ord(char) for char in marked if char in (comment_gate.CONTEXT_MARK, comment_gate.DOC_CONTINUATION)]
    assert control, "the fixture must carry both markers"
    assert comment_gate._claim_text(marked) == "Reverting the filter reds this test."
    assert comment_gate._claim_text(comment_gate.DOC_CONTINUATION + marked) == "Reverting the filter reds this test."
    # The other arrival order too: a context line whose text starts with the doc
    # marker. One pass in the wrong order leaves a marker behind (measured), so
    # this pins the loop rather than trusting "it is order-independent".
    # MUT: claim-text-two-passes -- collapsing the strip loop to one pass leaves a marker behind and reds this test.
    assert comment_gate._claim_text(comment_gate.CONTEXT_MARK + comment_gate.DOC_CONTINUATION + "x") == "x"

    for entry in claims:
        assert not any(ord(char) < 32 for char in entry.text), entry.text
        assert not any(ord(char) < 32 for char in entry.render()), entry.render()

def test_an_unusable_revision_refuses_instead_of_raising(tmp_path):
    """A revision git cannot be asked about must refuse, not traceback.

    `check_diff(root=..., rev=...)` is a public entry point (the module's CLI
    exposes `--rev`-shaped lanes), so an API-sourced revision carrying a NUL
    reaches `git show`. `subprocess` raises `ValueError` — NOT `OSError` — for
    an argument with a NUL, so an `except OSError` let it escape and took the
    caller (the merge gate) down with a traceback instead of a refusal.

    Measured with `except OSError` restored: this raises `ValueError`; with the
    guard it returns a refusal naming the file.
    MUT: nul-valueerror-guard -- narrowing the except clause back to OSError in _new_side_contents reds this test, ValueError escapes as a crash.
    """
    repo, diff = _repo_with_change(tmp_path, '"""A."""\n\nx = 1\n', '"""A."""\n\nx = 2\n')
    report = comment_gate.check_diff(diff, root = repo, rev = "HEAD\x00tail")
    assert not report.ok, report
    assert any("is not shown by the patch" in problem for problem in report.problems), report.problems

def _hunk_starts(diff: str) -> list[int]:
    """The NEW-side start line of every hunk in ``diff``."""
    starts: list[int] = []

    for raw in diff.splitlines():
        if raw.startswith("@@"):
            starts.append(int(raw.split("+")[1].split(",")[0].split(" ")[0]))

    return starts

class test_docstring_state_reads_the_whole_file:
    """The gate must judge a file by the FILE, not by the lines a patch shows.

    #310's walker advanced the docstring state over HUNK lines only. A patch
    shows what it changed, so a ``\"\"\"`` that CLOSES a docstring in a line the
    patch never shows reads as one that OPENS it, and every following line is
    MUT: whole-file-docstring-state -- with the hunk-only walk restored, the closing quote in an unshown line reads as an opener and the following prose lines are misjudged.
    judged as prose. hikari's artifact-retire branch is the standing corpus:
    the gate marked 8 more lines of ``packages/wasm/component_descriptor_test.py``
    as prose than the file has, and — because a code line read as prose can be
    refused as an anchorless claim — it refused to merge that PR at all.

    **No case here hand-computes a line number.** Each one writes two versions
    of a real file into a throwaway repository, asks git for the diff, and
    asserts on what the gate does with it. The earlier revision of this fix
    shipped fixtures with hand-written hunk headers and hand-counted payload
    lines; four of them were wrong in the same way the code was, so they
    agreed with each other and proved nothing.
    """

    def test_a_docstring_that_closes_between_hunks_keeps_the_file_in_scope(self, tmp_path):
        """A block opened ABOVE the patch and closed BELOW hunk 1 is prose — and ends there.

        The file opens a module docstring, and the patch edits one sentence
        INSIDE it (hunk 1) and one code line far below (hunk 2). Neither hunk
        shows the opening or the closing quote: they sit in lines the patch
        never touches, which is the ordinary shape of an edit.

        What the gate must do is judge the whole file: the edited sentence is
        prose, so it keeps claim candidacy, and it is reported (it names
        behaviour — ``reds`` — with no mutation anchor in reach). A walker that
        sees only the hunks never learns the docstring opened at line 1, so it
        MUT: whole-file-docstring-state -- reverting to the hunk-only walk reads hunk 1 as code and scans NOTHING, so the edited sentence is never reported.
        reads hunk 1 as code and scans NOTHING — silently dropping the one
        comment the change adds.

        Measured: with the file text, scanned=1, hits=1, and the claim is the
        edited sentence; without it, scanned=0 and a note about line 1.
        MUT: whole-file-docstring-state -- dropping the git-show contents in check_diff reds this test, the read side falls back to the blind walk.
        """
        before = '"""Module docstring.\n\n\nA sentence that reds nothing at all.\n\nSpans several lines so the quotes are\nnowhere near what the patch touches.\n"""\n\n' + _CONSTANTS + "\n\n\ndef test_a():\n    assert 1 == 1\n    payload = never_reds_alone\n"
        after = before.replace("A sentence that reds nothing at all.", "A sentence that reds nothing at all, revised.").replace("    assert 1 == 1\n", "    assert 2 == 2\n")
        repo, diff = _repo_with_change(tmp_path, before, after)
        starts = _hunk_starts(diff)
        assert len(starts) == 2, diff
        read = comment_gate.check_diff(diff, root = repo, rev = "HEAD")
        blind = comment_gate.check_diff(diff)
        assert read.scanned_lines == 1, read
        # The claim is the edited SENTENCE, on the line git says hunk 1 starts
        # on — the file's own line numbers, never a count written down here.
        # ``.text`` carries the continuation marker the docstring walk puts on a
        # prose line with no opener of its own, so ``.strip()`` reads the claim.
        assert [(claim.line, claim.text.removeprefix(comment_gate.DOC_CONTINUATION).strip()) for claim in read.claims] == [(starts[0], "A sentence that reds nothing at all, revised.")], (starts, read.claims)
        assert blind.scanned_lines == 0, blind

    def test_a_first_hunk_that_starts_late_is_judged_not_refused(self, tmp_path):
        """THE anti-over-refusal pin: a file whose first hunk starts past line 1.

        A module docstring at the top of the file, twenty lines of constants,
        and then the only thing the patch changes. Almost every real edit has
        this shape, and a hunk-only walk refuses every one of them with "line 1
        is not shown by the patch" — which is how an earlier revision of this
        fix would have blocked nearly every PR.

        The gate must JUDGE this diff: the docstring claim inside the hunk is
        reported (it is prose with no mutation anchor), and nothing is refused
        for want of the lines above it.
        """
        after = _module_docstring_file().replace("    # MUT:helper-returns-name -- dropping the return leaves the helper None\n", "    # Reverting the return reds this test and nothing else would notice.\n")
        repo, diff = _repo_with_change(tmp_path, _module_docstring_file(), after)
        starts = _hunk_starts(diff)
        assert starts and (min(starts) > 1), f"the case needs a first hunk past line 1: {starts}"
        report = comment_gate.check_diff(diff, root = repo, rev = "HEAD")
        assert not any("not shown by the patch" in problem for problem in report.problems), report.problems
        # The claim's line comes from the patch itself: one comment line, at the
        # hunk start — never a number counted in this file.
        message = "Reverting the return reds this test and nothing else would notice."
        assert [(claim.line, claim.text) for claim in report.claims] == [(starts[0], f"# {message}")], (starts, report.claims)

    def test_a_triple_quote_inside_a_string_literal_opens_no_block(self, tmp_path):
        """The fail-open in the other direction: a QUOTED delimiter is data.

        A test file that asserts about docstring delimiters spells them inside
        a string — ``re.search(r"(\'\'\'|\"\"\")[^\n]*", SHIM)``. Reading that
        as an opener left a block open for the rest of the file, so every later
        line was judged as prose and the gate refused the file with "the
        docstring ... is never closed". Measured on this repository's own
        ``tests/test_pyshim.py`` (line 53), which is a valid Python module whose
        last line is code.
        MUT: quoted-delimiter-not-opener -- removing the _inside_string_literal guard in _doc_open_at reds this test, the file is then refused as never-closed.

        Both delimiters, both quoting styles, and the escaped form the real
        file uses must all read as data; a genuine opener on the same line
        shape must still open.
        MUT: quoted-delimiter-not-opener -- removing the _inside_string_literal guard in _doc_open_at reds this test, quoted delimiters then open a never-closed block.
        """
        before = "x = 1\n\n\ndef t():\n" + '    assert not re.search(r"(\'\'\'|\\"\\"\\")[^\\n]*", S)\n' + "    # placeholder\n"
        after = before.replace("# placeholder", "# Reverting this reds the suite")
        repo, diff = _repo_with_change(tmp_path, before, after)
        report = comment_gate.check_diff(diff, root = repo, rev = "HEAD")
        # The file really does close every quote, so nothing may be refused for
        # want of a closer — that refusal is the bug this pins.
        assert not any("never closed" in problem for problem in report.problems), report.problems
        # And the comment claim in the same file is still found and judged.
        assert [claim.line for claim in report.claims] == [len(before.splitlines())], (report.claims, before)

    def test_a_triple_quote_inside_a_string_literal_is_not_an_opener(self):
        """The unit shape of the same rule, both delimiters and both quote kinds."""
        triple_double = '"' * 3
        triple_single = "'" * 3
        # data, never an opener
        # MUT: quoted-delimiter-unit-shapes -- removing the _inside_string_literal guard in _doc_open_at reds the three data-shape checks below.
        assert comment_gate._doc_open_at('assert not re.search(r"(' + triple_single + '|", S)') == ""
        assert comment_gate._doc_open_at("x = 'a " + triple_double + " b'") == ""
        assert comment_gate._doc_open_at('x = "' + triple_single + '"') == ""
        # a real opener of the same shape still opens
        assert comment_gate._doc_open_at('    ' + triple_double + 'Return the name.' + triple_double) == triple_double
        assert comment_gate._doc_open_at('PURE = ' + triple_double + 'pkg') == triple_double

    def test_an_unterminated_docstring_in_the_file_still_refuses(self, tmp_path):
        """The fail-closed half survives the whole-file read.

        The FILE really leaves its triple quote open. Reading the whole file
        does not make that knowable — it makes it certain — so the gate refuses
        and names the file, and the code line after the opener is judged on its
        own classification rather than silently becoming prose.
        MUT: whole-file-refusal-still-fails-closed -- deleting the never-closed note emission in docstring_span reds this test, the notes list goes empty.
        """
        before = '"""Closed header."""\n\n\ndef f():\n    return 1\n'
        after = '"""Header that is never closed.\n\n\ndef f():\n    x = "never"\n    return 1\n'
        repo, diff = _repo_with_change(tmp_path, before, after)
        report = comment_gate.check_diff(diff, root = repo, rev = "HEAD")
        assert not report.ok, report
        # The note is a PROBLEM of its own, not the anchorless-claim listing —
        # which quotes the offender's text and so also contains "never closed"
        # (a filter on that phrase alone passed with the note deleted; measured).
        # MUT: unterminated-note-own-problem -- deleting the never-closed note emission in docstring_span reds this test, the notes list goes empty.
        notes = [problem for problem in report.problems if "is never closed in the file" in problem]
        assert notes, report.problems
        assert notes[0].startswith("tests/test_x.py:"), notes
