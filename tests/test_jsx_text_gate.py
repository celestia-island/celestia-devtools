#!/usr/bin/env python3
"""Tests for the JSX/Vue comment-text gate (``celestia_devtools.lint.jsx_text_gate``).

The gate exists because chest #3237 shipped a five-line `//` note INSIDE JSX
children — rendered text on every roster row — through review, three deploys
and a green local suite. The class: JSX children and Vue templates are text;
`//` there is content, not a comment.

Controls, each with the mutation that proves it bites:

* :func:`test_the_field_shape_reds` / ``siblings`` / ``closer`` — the three
  placements of the same defect (MUT:tag-line-removed — gutting
  :func:`jsx_text_gate.is_jsx_tag_line` makes every one of them pass);
* :func:`test_the_code_shapes_stay_green` — generics and arrow tails are not
  tags (MUT:arrow-arm — dropping the `=>` arm reds it);
* :func:`test_an_expression_container_comment_stays_green` — `{…}` comments
  are real TypeScript comments;
* :func:`test_the_directive_is_not_a_mute_button` — the hatch needs a real
  reason (MUT:directive-floor-removed — dropping the length floor reds it);
* :func:`test_the_vue_pair` / :func:`test_unreadable_vue_text_refuses` — the
  template/script boundary and the fail-closed read
  (MUT:vue-block-state-removed — returning every line as template reds it);
* :func:`test_no_frontend_file_is_a_loud_skip` — the green line must mean
  something.

The corpus is synthetic diffs as string literals: the gate's input is a diff,
so the tests speak the exact shape the merge chain hands it.
"""

from __future__ import annotations
import pytest
from celestia_devtools.lint import jsx_text_gate


def _diff(path: str, body: tuple[str, ...]) -> str:
    """Wrap ``body`` (raw section lines, each ending in a newline) into one minimal file section."""
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n{''.join(body)}"


class test_the_tag_line_shapes:
    """The three placements of the defect, all rendered text."""

    def test_the_field_shape_reds(self):
        # The chest #3237 shape verbatim, minimized: a `//` note directly
        # under an opener. (MUT:tag-line-removed — gutting is_jsx_tag_line
        # makes this pass.)
        diff = _diff("src/Roster.tsx", (
            "@@ -10,6 +10,7 @@ export default defineComponent({\n",
            "   return (\n",
            "   <div class=\"row\">\n",
            "+    // shrink-0: once the column is bounded the avatar renders\n",
            "     <Avatar />\n",
            "   </div>\n",
            "   );\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert not result.ok
        assert [f.line for f in result.findings] == [12]
        assert result.findings[0].shape == "tag-line"

    def test_a_note_after_a_blank_line_still_reds(self):
        # The blank line does not leave the children: the nearest CODE line is
        # still the tag.
        diff = _diff("src/X.tsx", (
            "@@ -4,5 +4,7 @@\n",
            "     <span />\n",
            "+\n",
            "+    // sibling note after a blank line\n",
            "     <span />\n",
            "     </div>\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert [f.line for f in result.findings] == [6]

    def test_a_note_after_a_closer_reds_when_it_renders(self):
        # A `</div>` followed by a REAL sibling puts the note in the PARENT's
        # children — same class as the opener.
        diff = _diff("src/Y.tsx", (
            "@@ -1,3 +1,4 @@\n",
            "     </div>\n",
            "+    // trailing note in the parent\n",
            "     <span />\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        # The note is the FIRST added line: @@ starts at 1, the closer is
        # context, so the addition itself is new-side line 2.
        assert [f.line for f in result.findings] == [2]

    def test_a_note_before_a_closing_paren_is_trivia_not_text(self):
        # (adv round 1, S2): a comment between a JSX expression and its closing
        # paren is TypeScript trivia OUTSIDE any element — it renders nothing.
        diff = _diff("src/Y.tsx", (
            "@@ -1,4 +1,5 @@\n",
            "     </main>\n",
            "+    // TODO: move layout into a component\n",
            "   );\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.findings == ()
        assert result.ok

    def test_a_block_comment_opener_reds_too(self):
        diff = _diff("src/Z.tsx", (
            "@@ -1,3 +1,5 @@\n",
            "     <div>\n",
            "+    /* note kept across\n",
            "+       two lines */\n",
            "     </div>\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        # Only the OPENING line is reported (new-side line 2, the first added
        # line); the `*`/`*/` continuation is a comment body, not a finding.
        assert [f.line for f in result.findings] == [2]

    def test_removed_lines_never_become_context(self):
        # A removed tag above the added note is not the new side's context.
        diff = _diff("src/W.tsx", (
            "@@ -1,4 +1,3 @@\n",
            "-    <div>\n",
            "+    // a note whose tag was removed in the same hunk\n",
            "     <span />\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.findings == ()


class test_the_code_shapes_stay_green:
    """Lines that end in `>` without being tags must not fire."""

    def test_generics_and_arrows_are_not_tags(self):
        # The folded generic-arrow line is the shape the `=>` arm exists for:
        # it CONTAINS a `<` AND ends with `=>`, so without that arm the tag
        # walk would fire on it (MUT:arrow-arm — dropping the arm reds this).
        # .tsx on purpose: the gate judges only .tsx/.jsx/.vue, and a .ts file
        # holds no JSX at all — naming this fixture .ts would skip the whole
        # section and make every negative here pass vacuously.
        diff = _diff("src/Cache.tsx", (
            "@@ -1,4 +1,6 @@\n",
            "     const cache = new Map<string, number>();\n",
            "+    const f = <T,>(x: T) =>\n",
            "+      // a plain code comment after a folded generic arrow\n",
            "     const render = (item: T) =>\n",
            "+    // another plain code comment\n",
            "       renderItem(item);\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.findings == ()
        assert result.ok

    def test_an_expression_container_comment_stays_green(self):
        # `{` puts the comment back in TypeScript-land, where `//` IS a
        # comment.
        diff = _diff("src/V.tsx", (
            "@@ -1,4 +1,5 @@\n",
            "     <div>\n",
            "       {\n",
            "+      // a real TypeScript comment inside the container\n",
            "       value\n",
            "       }\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.findings == ()

    def test_an_unknown_previous_line_misses_instead_of_firing(self):
        # The hunk starts AT the comment (no context): the gate cannot know
        # what precedes it and chooses the quiet miss over a guess.
        diff = _diff("src/U.tsx", (
            "@@ -9,2 +9,3 @@\n",
            "+    // a note whose preceding code is outside the hunk\n",
            "     <span />\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.findings == ()

    def test_a_tag_in_one_hunk_never_judges_a_later_hunk(self):
        # (adv round 1, S2): `last_code` must reset at the `@@` sentinel, or a
        # tag in an unrelated earlier hunk fires on a later note.
        diff = _diff("src/A.tsx", (
            "@@ -8,4 +8,4 @@\n",
            "     <div>\n",
            "       <X />\n",
            "     </div>\n",
            "@@ -50,4 +50,5 @@\n",
            "\n",
            "+    // a genuine TypeScript comment in a later, unrelated function\n",
            "     other();\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.findings == ()


class test_the_directive_is_not_a_mute_button:
    """`jsx-text-gate-ok:` needs a reason of the documented floor."""

    def test_a_real_reason_passes_and_is_reported(self):
        # (MUT:directive-floor-removed — dropping the length floor reds this.)
        diff = _diff("src/T.tsx", (
            "@@ -1,3 +1,4 @@\n",
            "     <div>\n",
            "+    // documented sample text jsx-text-gate-ok: template-literal prose sample kept verbatim\n",
            "     </div>\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.ok
        assert len(result.directives) == 1

    def test_a_short_reason_does_not_pass(self):
        diff = _diff("src/S.tsx", (
            "@@ -1,3 +1,4 @@\n",
            "     <div>\n",
            "+    // note jsx-text-gate-ok: because\n",
            "     </div>\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert not result.ok

    def test_the_floor_is_visible_characters_with_substance(self):
        # (adv round 1, S1): twenty dots and twenty zero-width characters all
        # passed the bare-length form — the exemption printed nothing visible.
        for reason in ["." * 20, "_" * 20, "\u200b" * 20, "\ufeff" * 20]:
            diff = _diff("src/Q.tsx", (
                "@@ -1,3 +1,4 @@\n",
                "     <div>\n",
                f"+    // note jsx-text-gate-ok: {reason}\n",
                "     </div>\n",
            ))
            result = jsx_text_gate.check_diff(diff)
            assert not result.ok, f"a substance-free reason must not pass: {reason!r}"

    def test_a_padded_but_substantive_reason_passes(self):
        diff = _diff("src/P.tsx", (
            "@@ -1,3 +1,4 @@\n",
            "     <div>\n",
            "+    // note jsx-text-gate-ok: template literal sample, kept verbatim\n",
            "     </div>\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.ok
        assert len(result.directives) == 1

    def test_the_reason_window_is_the_line_itself_or_either_neighbour(self):
        diff = _diff("src/R.tsx", (
            "@@ -1,4 +1,5 @@\n",
            "     <div>\n",
            "+    // jsx-text-gate-ok: the reason rides the hunk line above the note\n",
            "+    // actual note line\n",
            "     </div>\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.ok
        # The exemption is visible once per exempted comment line the window
        # covers — the reason line is itself a comment line, so both count.
        assert len(result.directives) == 2


class test_the_vue_pair:
    """Templates have no `//` syntax; script blocks do."""

    TEXT = "<template>\n  <div>\n    <span />\n  </div>\n</template>\n"

    def test_a_template_comment_line_reds(self):
        # (MUT:vue-block-state-removed — making every line template reds the
        # script half below.)
        diff = _diff("src/Page.vue", (
            "@@ -2,4 +2,5 @@\n",
            "   <div>\n",
            "+      // this would render inside the template\n",
            "     <span />\n",
        ))
        result = jsx_text_gate.check_diff(diff, contents = {"src/Page.vue": self.TEXT.split(chr(10))})
        assert not result.ok
        assert result.findings[0].shape == "vue-template"

    def test_a_script_block_comment_stays_green(self):
        script = "<script setup>\nconst a = 1;\n// a real comment\n</script>\n" + self.TEXT
        diff = _diff("src/Page.vue", (
            "@@ -2,4 +2,5 @@\n",
            "   <div>\n",
            "+      // a real comment\n",
            "     <span />\n",
        ))
        result = jsx_text_gate.check_diff(diff, contents = {"src/Page.vue": script.split(chr(10))})
        assert result.findings == ()
        assert result.ok

    def test_unreadable_vue_text_refuses(self):
        # No contents, no checkout: the block state is unknowable and the
        # gate refuses rather than guessing (fail-closed).
        diff = _diff("src/Page.vue", (
            "@@ -2,4 +2,5 @@\n",
            "   <div>\n",
            "+      // block state unknowable\n",
            "     <span />\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.findings == ()
        assert len(result.problems) == 1
        assert "unknowable" in result.problems[0]

    def test_a_vue_file_without_comment_lines_skips_the_refusal(self):
        # The file-text requirement is only for judgement: an edit that adds
        # no comment-shaped line must not demand a checkout.
        diff = _diff("src/Page.vue", (
            "@@ -2,3 +2,4 @@\n",
            "   <div>\n",
            "+      <span new-graft />\n",
            "     <span />\n",
        ))
        result = jsx_text_gate.check_diff(diff)
        assert result.problems == ()
        assert result.ok


class test_the_vue_checkout_pretest:
    """`vue_needs_text` is the checkout-demand pre-test (adv S2 -> D4): True
    only when a .vue section ADDS a comment-shaped line."""

    def test_an_added_comment_line_demands_text(self):
        # (MUT:vue-needs-text — wedging the function False reds this.)
        diff = _diff("src/Page.vue", (
            "@@ -2,4 +2,5 @@\n",
            "   <div>\n",
            "+      // this line needs the template block state\n",
            "     <span />\n",
        ))
        assert jsx_text_gate.vue_needs_text(diff) is True

    def test_a_vue_edit_without_comment_lines_does_not(self):
        diff = _diff("src/Page.vue", (
            "@@ -2,3 +2,4 @@\n",
            "   <div>\n",
            "+      <span new-graft />\n",
            "     <span />\n",
        ))
        assert jsx_text_gate.vue_needs_text(diff) is False

    def test_a_tsx_addition_never_demands_it(self):
        diff = _diff("src/T.tsx", (
            "@@ -1,2 +1,3 @@\n",
            "     <div>\n",
            "+      // tsx judgements are hunk-local, no file text needed\n",
        ))
        assert jsx_text_gate.vue_needs_text(diff) is False


class test_the_loud_skip:
    def test_no_frontend_file_is_a_loud_skip(self):
        diff = _diff("README.md", "@@ -1 +1,2 @@\n hello\n+world\n")
        result = jsx_text_gate.check_diff(diff)
        assert result.ok
        assert result.skipped is not None
        assert "nothing to judge" in result.skipped

    def test_no_diff_at_all_is_a_loud_skip(self):
        result = jsx_text_gate.check_diff("")
        assert result.ok
        assert result.skipped is not None


class test_the_tag_line_predicate:
    """Unit table for :func:`jsx_text_gate.is_jsx_tag_line`."""

    @pytest.mark.parametrize("line", ["<div>", "<span className='x'>", "</div>", "<br/>", "<>", "  <Row key={k} />"])
    def test_tag_lines(self, line: str):
        assert jsx_text_gate.is_jsx_tag_line(line)

    @pytest.mark.parametrize("line", ["const render = (x) =>", "new Map<string, number>", "return (", "value", "<", "a > b", ""])
    def test_non_tag_lines(self, line: str):
        assert not jsx_text_gate.is_jsx_tag_line(line)
