#!/usr/bin/env python3
"""Tests for the pre-squash-merge gate (``celestia_devtools.vcs.pr_gate``).

The gate is the prevention layer for the 2026-11-20 ``probe-x`` incident: a
debug probe renamed a PR and the squash merge carried the polluted title into
``master`` as the commit subject.  Every check here is either a positive
(compliant input accepted) or a negative (a polluted/malformed input rejected)
— the negatives are the mutation evidence: deleting the corresponding gate
branch must turn them red.
"""

import inspect
import json
from pathlib import Path
import re
import pytest
import subprocess
from celestia_devtools.lint import comment_gate
from celestia_devtools.lint import same_day_pins as same_day_pins_module
from celestia_devtools.vcs.pr_gate import _gate, body_problems, check_pr, ledger_join, pilot_repos, title_problems
from celestia_devtools.vcs import pr_gate as pr_gate_module
from celestia_devtools.vcs.pr_gate import comment_waiver as pr_gate_comment_waiver

@pytest.fixture(autouse = True)
def _ledger_free(monkeypatch, tmp_path):
    """verify-ledger join（2026-12-08）：e2e 测试默认无账本、无 pilot——
    任何仓都不许在本机的真账本上做 join；join 行为有自己的专属测试
    （test_ledger_join），在那里用临时账本与显式 pilot 集合。
    """
    monkeypatch.setattr(pr_gate_module, "VERIFY_LEDGER_ROOT", tmp_path / "ledger")
    monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: set())

GOOD_TITLE = "✨ Make the workspace alias a required localized name with a preferred report language."
GOOD_RECORD = "verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=6 gates=5 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3"
#: A body that is clean for EVERY gate in the chain: real prose (so the body
#: gate has something to scan and finds nothing unsourced) plus a clean record.
#: The ellipsis form also passes the body gate (loud-skip lane), so this shape
#: is a fixture choice, not a control.
#: Prose only. A body that also carries the verify record is `GOOD_BODY +
#: GOOD_RECORD`, so a caller that supplies a DIFFERENT record cannot end up
#: with two (the record check refuses that) — the reason this is split.
GOOD_BODY = "Add the thing and update the docs.\n"
STRUCTURAL_BODY = "verify: doc_lint=0 rounds=1 clean=1 gates=1 s0=0 s1=0 s2=0 s3=0 hardcap=no"
FEATURE_FIRST_RECORD = (
    "feature-first: 2027-01-02 用户功能优先裁决 head=aaaaaaaaaaaaa；"
    "实跑 cargo test -p scepter --lib --noa_post_chain：62 passed / 0 failed (rc=0)."
)

class test_title:
    def test_compliant_accepted(self):
        assert title_problems(GOOD_TITLE) == []

    def test_pin_org_extension_accepted(self):
        assert title_problems("📌 Pin @celestia-island/hikari 0.55.435 with a same-day release-age exemption.") == []

    def test_too_short_rejected(self):
        # A perfect sentence cut down to 19 chars — ONLY the length rule can red it.
        assert any("too short" in p for p in title_problems("✨ Add the tiles."))

    def test_incident_title_rejected(self):
        # The real incident face: squash carried "probe-x (#2758)".
        assert title_problems("probe-x (#2758)")

    def test_no_emoji_rejected(self):
        assert title_problems("Fix the thing.")

    def test_lowercase_rejected(self):
        assert title_problems("✨ fix the thing.")

    def test_no_period_rejected(self):
        assert title_problems("✨ Fix the thing")

    def test_colon_prefix_rejected(self):
        assert title_problems("✨ Fix: the thing.")

    def test_topic_colon_rejected(self):
        assert title_problems("✨ Phase 6: Theme bridge.")

    def test_cjk_rejected(self):
        assert title_problems("✨ 中文标题")

    def test_in_title_pr_ref_rejected(self):
        assert title_problems("✨ Add the thing (#123).")
        assert title_problems("✨ Add the thing (# 123).")
        assert title_problems("✨ Add the thing （#123）.")
        assert title_problems("✨ Add the thing #123.")

    def test_version_word_rejected(self):
        # ≥20 chars + capitalized, so only the version rule can red them.
        fixture = "✨ Extend the support matrix for {v} clients before the cut."

        for v in ("v2", "v 2", "v\u200b2", "v١2"):
            candidate = fixture.format(v = v)
            assert title_problems(candidate), candidate

    def test_bare_probe_words_rejected(self):
        # Fixtures are deliberately LONGER than MIN_TITLE_LEN and capitalized so
        # the banned-word rule is the ONLY thing that can red them — otherwise
        # the length/uppercase rules mask it and the rule stays unpinned.
        for word, rest in (
            ("wip", "the release notes"),
            ("draft", "the migration guide"),
            ("probe", "the alias write path"),
            ("test", "the new handler"),
            ("tmp", "the scratch directory"),
            ("todo", "the remaining items"),
            ("fixme", "the flaky assertion"),
            ("placeholder", "text for the release notes")
        ):
            fixture = f"✨ {word.upper() if len(word) <= 3 else word.capitalize()} {rest} before the cut."
            assert title_problems(fixture), fixture

    def test_no_false_positive_on_substrings(self):
        # Tokenised matching: "testing"/"prober"/"testability" contain banned
        # literals but are real words — must pass (R-review-confirmed edge).
        assert not title_problems("✨ Improve testability of the scheduler.")
        assert not title_problems("🐛 Fix the prober startup race.")

class test_body:
    def test_compliant_accepted(self):
        assert body_problems(GOOD_RECORD) == []

    def test_feature_first_record_accepted(self):
        # The 2027-01-02 ruling's merge evidence: no three-seat counters, but the
        # ruling is cited, the merged head is pinned and the tests actually run
        # are named with their result.
        assert body_problems(FEATURE_FIRST_RECORD) == []

    def test_feature_first_english_record_accepted(self):
        body = (
            "feature-first: 2027-01-02 feature-first ruling head=aaaaaaaaaaaaa; "
            "ran vitest tests/dashboard.test.ts: 12 passed, rc=0."
        )
        assert body_problems(body) == []

    def test_feature_first_without_ruling_rejected(self):
        body = (
            "feature-first: head=aaaaaaaaaaaaa; ran cargo test -p scepter: 62 passed / 0 failed."
        )
        problems = body_problems(body)
        assert any("2027-01-02" in p for p in problems), problems

    def test_feature_first_without_head_rejected(self):
        body = (
            "feature-first: 2027-01-02 用户功能优先裁决；"
            "实跑 cargo test -p scepter --lib：62 passed / 0 failed (rc=0)."
        )
        problems = body_problems(body)
        assert any("head=<sha>" in p for p in problems), problems

    def test_feature_first_without_test_result_rejected(self):
        body = (
            "feature-first: 2027-01-02 用户功能优先裁决 head=aaaaaaaaaaaaa；"
            "this change was reviewed and is ready."
        )
        problems = body_problems(body)
        assert any("name the tests actually run" in p for p in problems), problems

    def test_feature_first_plus_verify_record_rejected(self):
        body = f"{GOOD_RECORD}\n{FEATURE_FIRST_RECORD}"
        problems = body_problems(body)
        assert any("both a `verify:` record and a feature-first" in p for p in problems), problems

    def test_feature_first_hidden_in_fence_rejected(self):
        body = f"```text\n{FEATURE_FIRST_RECORD}\n```"
        problems = body_problems(body)
        assert any("hides inside a fenced block" in p for p in problems), problems

    def test_feature_first_indented_rejected(self):
        problems = body_problems(f"    {FEATURE_FIRST_RECORD}")
        assert any("indented code block" in p for p in problems), problems

    def test_two_feature_first_records_rejected(self):
        problems = body_problems(f"{FEATURE_FIRST_RECORD}\n{FEATURE_FIRST_RECORD}")
        assert any("exactly one required" in p for p in problems), problems

    def test_missing_both_records_names_both(self):
        problems = body_problems("no merge record here")
        assert any("no `verify:` record and no `feature-first:`" in p for p in problems), problems

    def test_whole_line_backtick_accepted(self):
        # verify_account L348: the whole-line-backtick form parses like prose.
        assert body_problems(f"`{GOOD_RECORD}`") == []

    def test_list_item_accepted(self):
        # A plain list item is a record (verify_account accepts it).
        assert body_problems(f"- {GOOD_RECORD}") == []

    def test_structural_lane_accepted(self):
        assert body_problems(STRUCTURAL_BODY) == []

    def test_c4_stronger_record_accepted(self):
        body = "verify: rounds=5 clean=4 S0=0 S1=0 S2=0 S3=0 gates=2 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=4"
        assert body_problems(body) == []

    def test_missing_fields_rejected(self):
        # The placeholder template shape — malformed-record family.
        assert body_problems("verify: rounds=4 clean=3 head=aaaaaaaaaaaaa c3=3")

    def test_unknown_field_rejected(self):
        assert body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 hardcap=no gatez=1 head=aaaaaaaaaaaaa c3=3")

    def test_actual_over_cap_accepted_under_hardcap(self):
        # akivili #123's real shape: 8 rounds really run, capped bookkeeping.
        assert body_problems("verify: rounds=6 clean=3 S0=0 S1=0 S2=1 S3=3 gates=3 hardcap=yes budget=exhausted@3 post-cap=0 head=aaaaaaaaaaaaa c3=3 actual=8") == []

    def test_actual_below_rounds_rejected(self):
        problems = body_problems("verify: rounds=6 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=yes budget=exhausted@3 post-cap=0 head=aaaaaaaaaaaaa c3=3 actual=5")
        assert any("actual=5 < rounds=6" in p for p in problems), problems

    def test_actual_below_clean_plus_one_rejected(self):
        # Isolated exactly the way the authority's selftest isolates it
        # (rounds=2 clean=2 actual=2, no c3): every other predicate holds,
        # so clean+1 is the ONLY firing refusal — one problem, not a family.
        problems = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 actual=2")
        assert len(problems) == 1, problems
        assert "actual=2 < clean+1=3" in problems[0], problems

    def test_actual_absent_record_stays_accepted(self):
        # Absence neutrality (the R2 review's missing negative control): a
        # record without `actual` must not enter the block at all — the
        # doc-lint structural shape is the common no-streak record.
        assert body_problems("verify: doc_lint=0 rounds=1 clean=1 gates=1 s0=0 s1=0 s2=0 s3=0 hardcap=no") == []

    def test_actual_at_rounds_boundary_accepted(self):
        # Boundary pin for the rounds predicate alone: actual == rounds sits
        # on the `<` edge — a `<=` mutation reds this test (mutate:rounds-le)
        # while the other three predicates hold strictly below their edges —
        # clean+1=3 < 5, c3+1=4 < 5, cap 5 <= 6 with hardcap=no.
        assert body_problems("verify: rounds=5 clean=2 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3 actual=5") == []

    def test_actual_at_clean_plus_one_boundary_accepted(self):
        # Boundary pin for the clean+1 predicate alone: no `c3` (so the c3+1
        # predicate is guarded off), rounds=2 < actual=3, cap 3 <= 6 — actual
        # == clean+1 is exactly the floor, and a `<=` mutation reds this test
        # (mutate:clean-plus-one-le).
        assert body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 actual=3") == []

    def test_actual_at_cap_boundary_accepted_without_hardcap(self):
        # Boundary pin for the over-cap predicate alone: actual == 6 with
        # hardcap=no is exactly the ceiling — a `>=` mutation reds this test
        # (mutate:cap-ge) — while rounds/clean+1/c3+1 all hold strictly
        # below their edges.
        assert body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3 actual=6") == []

    def test_actual_is_wired_into_both_field_collections(self):
        # The predicates read `numbers["actual"]`, which only exists because
        # _COUNTER_FIELDS admits the key (integer shape check + population),
        # and the field is only admitted because _KNOWN_FIELDS lists it. The
        # akivili #123 defect was exactly a set mismatch between the two
        # implementations — pin this field's presence in BOTH collections:
        # removing either half reds this test (mutate:known-fields /
        # mutate:counter-fields).
        assert "actual" in pr_gate_module._KNOWN_FIELDS
        assert "actual" in pr_gate_module._COUNTER_FIELDS

    def test_actual_below_c3_plus_one_rejected(self):
        # c3=5 > actual=4 while rounds/clean still fit: ONLY the c3 predicate fires.
        problems = body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=5 actual=4")
        assert any("actual=4 < c3+1=6" in p for p in problems), problems

    def test_parallel_batch_accepted_and_dirty_refused(self):
        # The parallel accounting (2026-12-04 field law): a three-reviewer
        # batch with one reviewer of each kind relaxes the serial rounds
        # floor to rounds >= c3 — and only when the streak actually covers
        # it (a dirty parallel record is a wash switch and still refuses).
    # MUT:parallel-clean-floor-removed — deleting the clean<c3 guard turns
    # the dirty leg below red (delta-review-verified mutation).
        ok = body_problems("verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=0 gates=2 hardcap=no parallel=3 parallel-kinds=123 head=aaaaaaaaaaaaa c3=3")
        assert ok == [], ok
        dirty = body_problems("verify: rounds=3 clean=0 S0=1 S1=2 S2=9 S3=4 gates=1 hardcap=no parallel=3 parallel-kinds=123 head=aaaaaaaaaaaaa c3=3")
        assert any("clean=0" in p for p in dirty), dirty

    def test_lanes_triple_accepted_and_incomplete_or_dirty_refused(self):
        # 2026-12-17 user ruling B: the closure triple (lanes=123 or
        # adv|mut|seam) replaces the c3 floor. It never accepts a record without
        # gate evidence or with an unfixed blocker; a single lane name is a
        # delta record and passes.
        # MUT:lanes-triple-requires-gates-and-clean
        ok = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 lanes=123 head=aaaaaaaaaaaaa")
        assert ok == [], ok
        named = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 lanes=adv|mut|seam head=aaaaaaaaaaaaa")
        assert named == [], named
        nogates = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=0 lanes=123 head=aaaaaaaaaaaaa")
        assert any("gates=0" in p for p in nogates), nogates
        dirty = body_problems("verify: rounds=2 clean=2 S0=0 S1=1 S2=0 S3=1 gates=3 lanes=123 head=aaaaaaaaaaaaa")
        assert any("unfixed blockers" in p for p in dirty), dirty
        # Same policy for the NAMED spelling — the triple path must fire there
        # too, not only for the digit shorthand.  Before this leg the named
        # case was a no-op (the tokenizer read `adv,mut,seam` as `adv`, and
        # with gates=3/S1=0 both the delta and the triple path are green —
        # asserting `named == []` proved nothing). S1, both adv and mutation
        # reviews 2026-12-17.
        named_nogates = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=0 lanes=adv|mut|seam head=aaaaaaaaaaaaa")
        assert any("gates=0" in p for p in named_nogates), named_nogates
        named_dirty = body_problems("verify: rounds=2 clean=2 S0=0 S1=1 S2=0 S3=1 gates=3 lanes=adv|mut|seam head=aaaaaaaaaaaaa")
        assert any("unfixed blockers" in p for p in named_dirty), named_dirty
        # Comma is the FIELD separator: a comma inside the value truncates it,
        # which would turn a triple into a delta silently. Refused by name.
        comma = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=0 lanes=adv,mut,seam head=aaaaaaaaaaaaa")
        assert any("truncated" in p for p in comma), comma
        delta = body_problems("verify: rounds=1 clean=1 S0=0 S1=0 S2=0 S3=0 gates=1 lanes=mut")
        assert delta == [], delta
        # A delta is judged by the lanes policy alone: it never falls through
        # to the structural exemption (the authority returns from its lanes
        # branch without those clauses — S2, seam review 2026-12-17).
        # MUT:delta-never-falls-through
        delta_nogates = body_problems("verify: rounds=1 clean=0 S0=0 S1=0 S2=0 S3=0 gates=0 lanes=mut")
        assert delta_nogates == [], delta_nogates
        # The key is case-insensitive in the tokenizer (`Lanes=` lands as
        # `lanes`), so the comma guard must be too — a case-sensitive guard
        # let `Lanes=adv,mut,seam` through and the triple silently became a
        # delta again (S1 residual, R2 adv review 2026-12-17).  The `+` and the
        # full-width comma truncate the same way.
        for spelling in ("Lanes=adv,mut,seam", "lanes=adv+mut+seam", "lanes=adv，mut，seam", "lanes=adv mut seam"):
            dirty_upper = body_problems(f"verify: rounds=2 clean=2 S0=0 S1=1 S2=0 S3=1 gates=0 {spelling} head=aaaaaaaaaaaaa")
            assert dirty_upper, spelling
        # Duplicates / two seats are refused at the body level too: the
        # triple is "exactly one of each", and a reader must not guess which
        # spelling was meant (S2, seam review 2026-12-18).
        # MUT:lanes-exact-triple-or-one-seat
        for shape in ("lanes=adv|mut|seam|adv", "lanes=123|1", "lanes=adv|mut"):
            bad_shape = body_problems(f"verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 {shape} head=aaaaaaaaaaaaa")
            assert any("one lane of each kind" in p for p in bad_shape), (shape, bad_shape)
        # A lone digit is NOT a seat: 1/2/3 are the triple's numbering, so
        # `lanes=1` reads as "started the triple and stopped" — the authority
        # always refused it; the mirror's len==1 exemption let it through
        # (S1, heterogeneous adv review 2026-12-18).
        for lone_digit in ("lanes=1", "lanes=2", "lanes=3"):
            lone = body_problems(f"verify: rounds=1 clean=1 S0=0 S1=0 S2=0 S3=0 gates=1 {lone_digit}")
            assert any("one lane of each kind" in p for p in lone), (lone_digit, lone)
        # Three green reports cannot be declared with clean=0 — the comment
        # said so before the check existed (S2, seam review 2026-12-18).
        # MUT:lanes-triple-needs-a-clean-round
        no_clean = body_problems("verify: rounds=2 clean=0 S0=0 S1=0 S2=0 S3=1 gates=3 lanes=123 head=aaaaaaaaaaaaa")
        assert any("clean=0" in p for p in no_clean), no_clean

    def test_every_value_class_separator_truncates_by_name(self):
        # The guard is GENERIC (raw segment vs parsed value), not an
        # enumerated character list — the enumerated version never caught `;`
        # `；` `。` `(` `（`, all of which sit in the tokenizer's value-class
        # complement and truncate the triple into a delta (S1, heterogeneous
        # adv review 2026-12-18).
        # MUT:truncation-guard-generic
        for spelling in ("lanes=adv;mut;seam", "lanes=adv；mut；seam", "lanes=adv。mut。seam",
                         "lanes=adv(mut)seam", "lanes=adv（mut）seam"):
            problems = body_problems(f"verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=0 gates=3 {spelling} head=aaaaaaaaaaaaa")
            assert any("truncated" in p for p in problems), (spelling, problems)
        # The guard must not refuse legitimate trailing punctuation — the
        # tokenizer rstrips `. , ; )` and the shell may wrap the field
        # (S1, heterogeneous adv review 2026-12-18: the first version of this
        # guard refused all of these).
        # "Already whole" cases: the parse IS a complete declaration, so
        # whatever trails it is prose that may name a lane
        # (`lanes=123（见adv复核）`) — refusing those was the false positive.
        # MUT:truncation-guard-already-whole
        for legit in ("lanes=123.", "(lanes=adv|mut|seam)", "lanes=123（见 #1234）",
                      "lanes=mut（delta）", "lanes=123（见adv复核）", "lanes=123；见adv"):
            clean = body_problems(f"verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 {legit} head=aaaaaaaaaaaaa")
            assert clean == [], (legit, clean)
        # The key may carry spaces (`key[ \t]*=[ \t]*value` is the tokenizer's
        # own shape): a guard anchored on `lanes=` simply did not see
        # `lanes = adv,mut,seam` and the triple silently became a delta
        # (S2, same review).  A value that STARTS with a separator vanished
        # from the tokenizer entirely (S2, same review).
        for slipped in ("lanes = adv,mut,seam", "Lanes = adv,mut,seam"):
            spaced = body_problems(f"verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=0 gates=3 {slipped} head=aaaaaaaaaaaaa")
            assert any("truncated" in p for p in spaced), (slipped, spaced)
        # The whitespace-split guard must follow the tokenizer's key shape
        # too: `lanes = adv mut seam` (space before and after the "=", then a
        # space-separated list) was NOT caught while the guard was anchored on
        # `lanes=` (S1, the heterogeneous mutation review 2026-12-18: relaxing
        # the guard without a matching test left that mutation alive).
        # MUT:lane-split-guard-key-spaces
        for spaced_split in ("lanes = adv mut seam", "lanes =adv mut seam", "Lanes = adv mut seam"):
            split = body_problems(f"verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=0 gates=1 {spaced_split} head=aaaaaaaaaaaaa")
            assert any("splits the lanes value" in p for p in split), (spaced_split, split)
        for leading in ("lanes=,123", "lanes=+123"):
            vanished = body_problems(f"verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=0 gates=3 {leading} head=aaaaaaaaaaaaa")
            assert any("no readable value" in p for p in vanished), (leading, vanished)

    def test_lanes_incomplete_and_unknown_refused(self):
        # Negative controls: an incomplete digit set and an unknown lane name
        # are both refused — a lanes declaration never silently degrades into
        # "a closure" when three lanes were claimed.
        # MUT:lanes-incomplete-refused
        incomplete = body_problems("verify: rounds=1 clean=1 S0=0 S1=0 S2=0 S3=0 gates=1 lanes=12 head=aaaaaaaaaaaaa")
        assert any("not one lane of each kind" in p for p in incomplete), incomplete
        unknown = body_problems("verify: rounds=1 clean=1 S0=0 S1=0 S2=0 S3=0 gates=1 lanes=bogus")
        assert any("unknown lane" in p for p in unknown), unknown

    def test_models_heterogeneity_shape_and_policy(self):
        # T2 heterogeneity: two provider families are accepted; one family (or
        # the same provider twice) never satisfies it and is refused.
        # MUT:heterogeneity-single-family-refused
        ok = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 lanes=123 head=aaaaaaaaaaaaa models=celestia/glm-5.3-flash|zai-coding-cn/glm-5.3-flash")
        assert ok == [], ok
        one = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 lanes=123 head=aaaaaaaaaaaaa models=celestia/glm-5.3-flash")
        assert any("one provider family" in p for p in one), one
        same = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 lanes=123 head=aaaaaaaaaaaaa models=celestia/glm-5.3-flash|celestia/deepseek-flash")
        assert any("one provider family" in p for p in same), same
        malformed = body_problems("verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=1 gates=3 lanes=123 head=aaaaaaaaaaaaa models=oops")
        assert any("invalid entry" in p for p in malformed), malformed
        # Parity with the authority (seam review 2026-12-17): models= on an old
        # c3 record is NOT judged by the lanes policy on either side — the
        # mirror used to refuse it while the scanner passed it.
        old_c3 = body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=2 head=aaaaaaaaaaaaa c3=3 models=celestia/glm-5.3-flash")
        assert old_c3 == [], old_c3


    def test_actual_over_cap_accepted_without_hardcap(self):
        # 2026-12-04: no upper cap on actual — the over-cap/hardcap
        # bookkeeping relation is retired together with the rounds cap
        # itself (the parity corpus flips this body the same way).
        problems = body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3 actual=7")
        assert problems == [], problems

    def test_actual_non_integer_rejected(self):
        problems = body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3 actual=many")
        assert any("actual='many' is not a non-negative integer" in p for p in problems), problems

    def test_duplicate_field_rejected(self):
        assert body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 hardcap=no head=aaaaaaaaaaaaa c3=3 c3=3")

    def test_clean_gt_rounds_rejected(self):
        assert body_problems("verify: rounds=4 clean=9 S0=0 S1=0 S2=0 S3=0 hardcap=no head=aaaaaaaaaaaaa c3=3")

    def test_hardcap_enum_rejected(self):
        assert body_problems("verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 hardcap=maybe head=aaaaaaaaaaaaa c3=3")

    def test_indented_record_rejected(self):
        # The RECORD LINE itself is indented (a template shape).
        assert body_problems(f"    {GOOD_RECORD}")

    def test_tab_indented_record_rejected(self):
        assert body_problems(f"\t{GOOD_RECORD}")

    def test_quote_record_rejected(self):
        assert body_problems(f"> {GOOD_RECORD}")

    def test_tilde_fenced_record_rejected(self):
        assert body_problems(f"~~~\n{GOOD_RECORD}\n~~~")

    def test_backtick_fenced_record_rejected(self):
        assert body_problems(f"```\n{GOOD_RECORD}\n```")

    def test_unclosed_fence_rejected(self):
        # Pin the DIAGNOSTIC, not just truthiness: the unclosed branch and the
        # hidden-record branch are one decision with two messages, and only the
        # text distinguishes them.
        problems = body_problems(f"```\n{GOOD_RECORD}")
        assert any("never closes" in p for p in problems), problems
        assert not any("hides inside" in p for p in problems), problems

    def test_fenced_hidden_second_record_rejected(self):
        # Prose record + a fenced "kept for provenance" record = ambiguous set.
        body = (
            f"{GOOD_RECORD}\n\n```text\n"
            "verify: rounds=3 clean=2 S0=0 S1=0 S2=0 S3=0 gates=2 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=2\n"
            "```"
        )
        assert body_problems(body)

    def test_no_record_rejected(self):
        assert body_problems("no verify record here")

    def test_two_prose_records_rejected(self):
        # The one place the gate could be LOOSER than the detector: two valid
        # prose records are malformed_record for the scanner.
        two = (
            "verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=6 gates=5 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3\n"
            "verify: rounds=5 clean=4 S0=0 S1=0 S2=0 S3=1 gates=6 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=4\n"
        )
        assert any("exactly one" in p for p in body_problems(two))

    def test_hidden_fenced_record_spelling_variants(self):
        # The authority matches fenced records with RECORD_RE, not a prefix
        # test — these spellings must be caught too.
        prose = "verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=6 gates=5 hardcap=no budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3"

        for hidden in ("verify:rounds=4 clean=3 head=aaaaaaaaaaaaa c3=3", "**verify:** rounds=4 clean=3 c3=3", "1. verify: rounds=4 clean=3 c3=3"):
            body = f"{prose}\n\n```text\n{hidden}\n```"
            assert any("hides inside a fenced block" in p for p in body_problems(body)), hidden

    def test_unclosed_fence_without_record_is_fine(self):
        # The authority only reds an unclosed fence that SWALLOWS a record; a
        # trailing unfinished code sample must not block a legal body.
        body = f"{GOOD_RECORD}\n\n```python\nx = 1\n"
        assert body_problems(body) == []

    def test_non_integer_counter_is_a_diagnostic_not_a_crash(self):
        # `c3=3）` (full-width paren) is the real-world shape the authority
        # calls malformed_record; the gate must report, never raise.
        body = (
            "verify: doc_lint=0 rounds=1 clean=1 gates=1 s0=0 s1=0 s2=0 s3=0 hardcap=no"
            "（纯版本号结构变更；功能验证见 #1374 正文 c3=3）"
        )
        problems = body_problems(body)
        assert problems and any("not a non-negative integer" in p for p in problems)

class test_check_pr:
    def _pr(self, **overrides):
        # body 的 head= 必须与载荷 head 同树（check_pr 的 join 交叉校验）；
        # 显式覆盖 head 时从覆盖值取。
        head_sha = (overrides.get("head") or {"sha": "a" * 40})["sha"]
        record = re.sub(r"head=[0-9a-f]+", f"head={head_sha[:13]}", GOOD_RECORD)
        payload = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + record, "head": {"sha": head_sha}, "base": {"ref": "master"}}
        payload.update(overrides)
        return payload

    def test_clean_pr_passes(self):
        assert check_pr(self._pr(), expect_head = "a" * 40) == []

    def test_feature_first_pr_passes(self):
        record = FEATURE_FIRST_RECORD.replace("aaaaaaaaaaaaa", "a" * 13)
        problems = check_pr(self._pr(body = GOOD_BODY + record), expect_head = "a" * 40)
        assert problems == []

    def test_feature_first_head_mismatch_rejected(self):
        record = FEATURE_FIRST_RECORD.replace("aaaaaaaaaaaaa", "b" * 13)
        problems = check_pr(self._pr(body = GOOD_BODY + record), expect_head = "a" * 40)
        assert any("feature-first record head=" in p and "does not match" in p for p in problems), problems

    def test_head_mismatch_rejected(self):
        problems = check_pr(self._pr(head = {"sha": "b" * 40}), expect_head = "a" * 40)
        assert any("does not match the reviewed" in p for p in problems)

    def test_short_head_prefix_accepted(self):
        assert check_pr(self._pr(), expect_head = "a" * 12) == []

    def test_closed_rejected(self):
        problems = check_pr(self._pr(state = "closed"), expect_head = "a" * 40)
        assert any("not open" in p for p in problems)

    def test_mergeable_unknown_hint(self):
        problems = check_pr(self._pr(mergeable = None), expect_head = "a" * 40)
        assert any("retry" in p for p in problems)

    def test_conflicted_rejected(self):
        problems = check_pr(self._pr(mergeable = False), expect_head = "a" * 40)
        assert any("conflicts" in p for p in problems)

    def test_empty_title_rejected(self):
        problems = check_pr(self._pr(title = ""), expect_head = "a" * 40)
        assert problems

    def test_empty_body_rejected(self):
        problems = check_pr(self._pr(body = ""), expect_head = "a" * 40)
        assert any("verify" in p for p in problems)

#: What a ``gh api`` diff read answers for a PR with no test-file changes:
#: the comment gate must find "nothing to judge" and not skip silently.
#: A diff with no test-file changes: the comment gate must SKIP it out loud.
NEUTRAL_DIFF = "diff --git a/src/neutral.ts b/src/neutral.ts\n--- a/src/neutral.ts\n+++ b/src/neutral.ts\n@@ -1,0 +1,1 @@\n+// nothing behaviour-claiming here\n"

class _FakeRunner:
    """Stand-in for ``subprocess.run`` returning canned ``gh api -i`` output.

    The comment gate reads the PR diff through the same ``gh_api``, so a canned
    response list alone would be shifted by that read. A diff request (the
    ``Accept: application/vnd.github.diff`` header) is answered with
    :data:`NEUTRAL_DIFF` and consumes NO canned response unless one is queued
    for it — the merge-path tests care about the JSON calls, and this keeps
    their response lists unchanged.
    """

    def __init__(self, responses, commits = None, compare = None):
        self.responses = list(responses)
        self.commits = commits
        self.compare = compare if compare is not None else {"status": "identical", "behind_by": 0, "ahead_by": 0}
        self.calls: list[tuple] = []

    def __call__(self, cmd, **kwargs):
        argv = [str(part) for part in cmd]
        accepted = ""

        for index, part in enumerate(argv):
            if (part == "-H") and ((index + 1) < len(argv)):
                accepted = argv[index + 1]

        if "vnd.github.diff" in accepted:
            self.calls.append(tuple(argv))

            class _diff_response:
                returncode = 0
                stdout = "HTTP/2.0 200 OK\n\n" + NEUTRAL_DIFF
                stderr = ""

            return _diff_response()

        # The artifact gate asks `/pulls/<n>/files`; like the diff read it must
        # not consume a queued payload, or every existing response list shifts.
        if "/files" in " ".join(argv):
            self.calls.append(tuple(argv))

            class _files_response:
                returncode = 0
                stdout = 'HTTP/2.0 200 OK\n\n[{"filename": "docs/readme.md"}, {"filename": "packages/wasm/qr/wit/qr.wit"}]'
                stderr = ""

            return _files_response()

        # The trailer read before a squash asks `/pulls/<n>/commits`; it must not
        # consume a queued payload either, or every merge-path list shifts by one.
        # `commits` is the stand-in's commit list (None = no commits, no trailers).
        if ("/commits" in " ".join(argv)) and ("/pulls/" in " ".join(argv)):
            self.calls.append(tuple(argv))

            class _commits_response:
                returncode = 0
                stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.commits or [])
                stderr = ""

            return _commits_response()

        # The gates that read one file at one commit ask
        # `/contents/<path>?ref=<sha>`. Like the diff and file-list reads, that
        # must not consume a queued payload: the merge-path tests queue what the
        # /pulls calls should answer. 404 is the ordinary case for a repository
        # carrying no such file.
        if "/contents/" in " ".join(argv):
            self.calls.append(tuple(argv))

            class _contents_response:
                returncode = 1
                stdout = 'HTTP/2.0 404 Not Found\n\n{"message": "Not Found"}'
                stderr = ""

            return _contents_response()

        # The merged-check gate asks `/compare/master...<base>`; like the other
        # side reads it must not consume a queued payload.
        if "/compare/" in " ".join(argv):
            self.calls.append(tuple(argv))

            class _compare_response:
                returncode = 0
                stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.compare)
                stderr = ""

            return _compare_response()

        self.calls.append(tuple(cmd))

        class _P:
            returncode = 0
            stdout = ""
            stderr = ""

        p = _P()
        status, body = self.responses.pop(0)
        p.returncode = 0 if status < 400 else 1
        p.stdout = f"HTTP/2.0 {status} OK\n\n" + json.dumps(body)
        return p

class test_merge_path:
    def _pr(self):
        return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}

    def test_check_passes_on_a_clean_pr(self, capsys):
        runner = _FakeRunner([(200, self._pr())])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0
        assert "gate passed" in capsys.readouterr().out

    def _lanes_pr(self, lanes: str):
        body = GOOD_BODY + f"verify: rounds=2 clean=2 s0=0 s1=0 s2=0 s3=1 gates=3 lanes={lanes} head=" + ("a" * 40) + "\n"
        return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": body, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}

    def test_lanes_gate_demands_three_reports_only_for_a_complete_triple(self, tmp_path, monkeypatch, capsys):
        # Wiring test for the `_declares_lanes` line in _gate (S1, adv + seam
        # reviews 2026-12-17: a constant True or a constant False both left the
        # suite green).  A delta (`lanes=mut`) must NOT be sent to
        # require_lanes; a complete triple must.
        # MUT:require-lanes-wiring
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"r"})
        root = tmp_path / "ledger"
        root.mkdir()
        (root / "o__r.jsonl").write_text(json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "o/r", "head": "a" * 40, "agent": "mut", "commands": [{"argv": [], "exit": 0}]}) + "\n", encoding = "utf-8")
        monkeypatch.setattr(pr_gate_module, "VERIFY_LEDGER_ROOT", root)
        # delta: only the mutation seat reported — the join must be satisfied.
        runner = _FakeRunner([(200, self._lanes_pr("mut"))])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0, capsys.readouterr().out
        # triple: the same one report is NOT enough.
        runner = _FakeRunner([(200, self._lanes_pr("123"))])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1, capsys.readouterr().out

    def test_merge_subject_match_is_rc0(self, capsys):
        runner = _FakeRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#1)\n\nbody"}})])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        out = capsys.readouterr().out
        assert "merged subject verified" in out
        # The squash must NOT carry an explicit subject (that would bypass the
        # gate).  The merge call is the second one; assert its argv is subject-free.
        merge_call = runner.calls[1]
        assert "--subject" not in " ".join(merge_call)

    def test_merge_subject_mismatch_is_rc2(self, capsys):
        runner = _FakeRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": "probe-x (#1)"}})])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 2
        assert "≠ expected" in capsys.readouterr().out

    def test_unreadable_commit_is_rc2_without_pollution_claim(self, capsys):
        runner = _FakeRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (500, {}), (500, {})])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 2
        out = capsys.readouterr().out
        assert "COMMIT-GET-FAILED" in out
        assert "no pollution marker written" in out

    def test_refused_gate_never_issues_the_merge(self, capsys):
        pr = self._pr()
        pr["title"] = "probe-x (#2758)"
        runner = _FakeRunner([(200, pr)])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 1
        assert _writes(runner) == [], "a refused gate must not reach the merge PUT"

    def test_head_moved_after_review_is_refused(self, capsys):
        pr = self._pr()
        runner = _FakeRunner([(200, pr)])
        assert _gate("o/r", 1, "b" * 40, allow_cjk = False, do_merge = True, runner = runner) == 1
        assert "does not match the reviewed" in capsys.readouterr().err
        assert _writes(runner) == []

    def test_non_master_base_refused(self, capsys):
        pr = self._pr()
        pr["base"] = {"ref": "dev"}
        runner = _FakeRunner([(200, pr)])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        assert "only merges into" in capsys.readouterr().err

    def test_put_rejected_status_fails_closed(self, capsys):
        runner = _FakeRunner([(200, self._pr()), (405, {"message": "Pull request is not mergeable"})])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 1
        assert "merge request failed" in capsys.readouterr().err

class test_round2_regressions:
    def test_missing_base_is_refused(self):
        problems = check_pr({"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}}, expect_head = "a" * 40)
        assert any("no base branch" in p for p in problems)

    def test_decorated_record_matches_the_authority(self):
        # The authority strips emphasis/inline-code from EVERY record; a
        # conditional strip made the mirror diverge both ways.  Both directions:
        # a backticked VALUE must still parse (`rounds=`4`` → 4), and a
        # decorated value that parses differently must land on the same verdict
        # as the detector (`c3=3*4` → 34, i.e. rounds 4 < c3+1).
        ok = (
            "verify: rounds=`4` clean=3 S0=0 S1=0 S2=0 S3=6 gates=5 hardcap=no "
            "budget=ok post-cap=0 head=aaaaaaaaaaaaa **c3=3**"
        )
        assert body_problems(ok) == []
        looser = "verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=6 gates=5 hardcap=no " "budget=ok post-cap=0 head=aaaaaaaaaaaaa c3=3*4"
        assert any("max(4, c3+1)" in p for p in body_problems(looser))

    def _pr(self):
        return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}

    def test_empty_commit_message_is_unreadable_not_a_crash(self, capsys):
        runner = _FakeRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"sha": "c" * 40, "commit": {}})])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 2
        out = capsys.readouterr().out
        assert "COMMIT-GET-FAILED" in out

    def test_merge_without_sha_is_an_anomaly_not_success(self, capsys):
        runner = _FakeRunner([(200, self._pr()), (200, {"merged": True})])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 2
        out = capsys.readouterr().out
        assert "MERGE-RESPONSE-ANOMALY" in out
        # And the bogus readback endpoint must never be called.
        assert not any(c[-1].endswith("/commits/") for c in runner.calls)

    def test_transport_failure_is_not_dressed_as_an_http_code(self, capsys):
        class _Boom:
            def __call__(self, cmd, **kwargs):
                class _P:
                    returncode = 1
                    stdout = ""
                    stderr = 'Get "https://api.github.com/": TLS handshake timeout'

                return _P()

        assert _gate("o/r", 1, None, allow_cjk = False, do_merge = False, runner = _Boom()) == 1
        err = capsys.readouterr().err
        assert "transport failure" in err
        assert "http=" not in err

def _writes(runner) -> list[tuple]:
    """The gh calls that WRITE (``-X`` verb or an ``--input`` payload).

    Counting raw calls would fail the moment the gate reads anything else —
    the comment gate's diff read is a GET — so the "must not merge" assertions
    count writes, which is what they actually mean.
    """
    return [call for call in runner.calls if ("--input" in call) or ("-X" in call)]

class _RecordingRunner(_FakeRunner):
    """FakeRunner that also records the stdin payload of each WRITE call.

    Only ``--input -`` calls carry a payload; the comment gate's diff read does
    not, and recording a ``None`` for it would shift every index the write-shape
    assertions use.
    """

    def __init__(self, responses, commits = None):
        super().__init__(responses, commits)
        self.inputs: list[str | None] = []

    def __call__(self, cmd, **kwargs):
        argv = [str(part) for part in cmd]

        if "--input" in argv:
            self.inputs.append(kwargs.get("input"))

        return super().__call__(cmd, **kwargs)

class test_merge_write_shape:
    """The gate's ONLY write action must be pinned (round-2 S2)."""

    def _pr(self):
        return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}

    def test_squash_request_shape(self):
        runner = _RecordingRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#7)"}})])
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        assert len(runner.inputs) == 1, runner.inputs
        merge_argv = [list(call) for call in runner.calls if "/merge" in " ".join(call)][0]
        assert merge_argv == ["gh", "api", "-i", "repos/o/r/pulls/7/merge", "-X", "PUT", "--input", "-"], merge_argv
        payload = json.loads(runner.inputs[0] or "{}")
        # `sha` pins the validated head server-side: a push between the GET and
        # the PUT must answer 409 instead of merging an unreviewed commit.
        # `commit_title` pins the landed subject to the gate-validated PR
        # title server-side: a single-commit PR would otherwise land its head
        # commit's own subject, and GitHub cannot be asked afterwards.
        assert payload == {"merge_method": "squash", "sha": "a" * 40, "commit_title": f"{GOOD_TITLE} (#7)"}, payload

    def test_a_zero_width_title_cannot_land_verbatim(self):
        """The gate admits a title whose only defect is a leading ZWSP
        (title_problems normalises before linting — see
        test_leading_zwsp_is_stripped_not_fatal). Pinning the RAW title
        would put that invisible character into master's subject and the
        readback — comparing the same raw string — would certify it. The
        pin must carry the NORMALISED title, i.e. what was validated.

        measured: pinning the raw title instead of the normalised one reds
        this test — the U+200B lands in the subject.
        mutate: title-raw-strip
        """
        zwsp_title = "\u200b" + GOOD_TITLE
        pr = dict(self._pr(), title = zwsp_title)
        runner = _RecordingRunner([(200, pr), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#7)"}})])
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        payload = json.loads(runner.inputs[0] or "{}")
        assert "\u200b" not in payload["commit_title"], payload
        assert payload["commit_title"] == f"{GOOD_TITLE} (#7)", payload

    def test_the_pin_does_not_rewrite_the_authors_numerals(self):
        """_normalise_title transliterates eastern-arabic digits so the CHECKS
        can see the numeral a reader sees. Pinning that form would ship a
        subject whose digits differ from the approved PR title -- a silent
        rewrite. The pin strips invisible noise only.

        measured: pinning the normalised (transliterated) form reds this
        test -- the landed subject carries ASCII digits.
        mutate: title-transliterate-on-pin
        """
        arabic = "✨ Ship the ٢٠٢٦ roadmap to the fleet."
        pr = dict(self._pr(), title = arabic)
        runner = _RecordingRunner([(200, pr), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{arabic} (#7)"}})])
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        payload = json.loads(runner.inputs[0] or "{}")
        assert "٢٠٢٦" in payload["commit_title"], payload
        assert "2026" not in payload["commit_title"], payload

    def test_the_pin_survives_the_trailer_path(self):
        """The trailer branch is a SEPARATE payload build — the one the
        family's incident shape actually takes (single commit + review
        amend + Co-authored-by). A pin that only lands on the no-trailer
        branch would leave every attributed merge deriving its subject
        again.

        measured: dropping commit_title from the trailer branch reds this
        test on the missing key while the rest of the suite stays green.
        mutate: title-unpinned-on-trailers
        """
        commits = [{"commit": {"message": "🛡️ An amended head subject.\n\nCo-authored-by: demiurge <d@x>"}}]
        runner = _RecordingRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#7)"}})], commits = commits)
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        payload = json.loads(runner.inputs[0] or "{}")
        assert payload["commit_title"] == f"{GOOD_TITLE} (#7)", payload
        assert payload["commit_message"] == "Co-authored-by: demiurge <d@x>", payload
        # The head commit's wording appears nowhere in the squash inputs.
        assert "amended head" not in json.dumps(payload), payload

    def test_an_amended_head_cannot_rename_the_squash(self):
        """The pr-title-pollution family: the PR title is ✨-one-thing, the
        head commit's own subject says something else (post-creation
        review amends), GitHub derives the squash subject from the single
        head commit, and master lands the unsynced wording. Ten markers
        sit in _alerts/log between probe-x (2026-11-20) and hikari #1900
        (2026-12-12), across three observed causes — post-amend divergence,
        title-edit propagation races, and divergence at PR creation; the
        pinned commit_title covers all of them.

        mutate: title-unpinned (the payload loses commit_title and this
        test fails on the commit_title key — GitHub would derive the
        amended subject again).
        """
        amended_subject = "🛡️ Harden the guard to the round-2 mutation review's own escapes."
        commits = [{"commit": {"message": f"{amended_subject}\n\nBody of the amended head."}}]
        runner = _RecordingRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#7)"}})], commits = commits)
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        payload = json.loads(runner.inputs[0] or "{}")
        # The landed title is the gate-validated PR title — NOT the head
        # commit's divergent subject, whatever the review rounds did to it.
        assert payload["commit_title"] == f"{GOOD_TITLE} (#7)", payload
        # The head commit's own wording must not ride along anywhere in the
        # squash inputs (a commit_message assembled from the head subject
        # would smuggle it back into the landed message).
        # Decoded comparison: json.dumps(ensure_ascii=True) escapes the
        # leading emoji, so a membership test on the dumped string can never
        # fail. The landed message is what the server decodes, so compare that.
        # mutate: title-decoded-assert
        # measured: smuggling the head subject into commit_message reds this
        # assertion; the serialised form let it pass.
        # mutate: amended-subject-into-body
        landed = (payload.get("commit_title") or "") + "\n" + (payload.get("commit_message") or "")
        assert amended_subject not in landed, payload

    def test_trailers_reach_the_squash_body(self):
        """GitHub's default squash body is a list of commit titles and drops every
        trailer; the gate reads them off the PR's commits and passes them as the
        body.  Thirty kotama merges lost their Co-authored-by before this.

        mutate: trailers-dropped (a merge that ignores `_pull_trailers` lands the
        PUT without commit_message; the equality on the body fails on its first
        line, and the shape it would leave is the one kotama lived with).

        mutate: trailers-always-added (a merge that never omits commit_message
        fails the no-trailers case below; the unreadable-list case never blocks
        the PUT, so a merge that refuses on a 500 fails that one).
        """
        commits = [
            {"commit": {"message": "🐛 Fix it.\n\nLonger body.\n\nCo-authored-by: demiurge <d@x>\nAI-generated with x.\n\nSigned-off-by: 伊欧 <l@x>"}},
            {"commit": {"message": "📝 Typo.\n\nCo-authored-by: demiurge <d@x>"}},
            {"commit": {"message": "plain commit, no trailer"}},
            # A trailer quoted mid-line is prose: it never begins the line, so
            # the any-paragraph scan never collects it. mutate: midline-quoted
            # (a scan that searches instead of prefixes also lifts this one, and
            # the equality below fails on the extra entry).
            {"commit": {"message": "prose that quotes a trailer mid-line:\n\nsee Co-authored-by: someone, in the body"}}
        ]
        runner = _RecordingRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#7)"}})], commits = commits)
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        payload = json.loads(runner.inputs[0] or "{}")
        assert payload["sha"] == ("a" * 40)
        # Deduplicated, in first-seen order, and only from the last paragraph:
        # the prose quote is not a trailer.
        # Body only — GitHub always adds the title itself; a title inside the
        # body came out twice on #332, and this equality never passes with one.
        # mutate: title-in-body (a commit_message that starts with the title
        # fails this equality on its first line).
        assert payload["commit_message"] == (
            "Co-authored-by: demiurge <d@x>\nSigned-off-by: 伊欧 <l@x>"
        ), payload["commit_message"]

    def test_no_trailers_leaves_the_body_to_github(self):
        """A PR whose commits carry no trailer is merged exactly as before: no
        commit_message key, so GitHub's default body applies.  The fix must not
        change the shape of every other merge — which is also why the commits
        read is bypassed in the fake runner rather than queued: the eight
        existing merge-path tests keep their response lists untouched."""
        runner = _RecordingRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#7)"}})])
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        payload = json.loads(runner.inputs[0] or "{}")
        assert payload == {"merge_method": "squash", "sha": "a" * 40, "commit_title": f"{GOOD_TITLE} (#7)"}, payload

    def test_an_unreadable_commit_list_does_not_block_the_merge(self):
        """The trailer read is best-effort: a transport failure on the commits
        GET merges with GitHub's default body rather than refusing — attribution
        is worth having, not worth a blocked merge for."""

        class _BoomOnce:
            def __init__(self, inner):
                self.inner = inner
                self.failed = False

            def __call__(self, cmd, **kwargs):
                argv = " ".join(str(p) for p in cmd)

                if ("/commits" in argv) and ("/pulls/" in argv) and not self.failed:
                    self.failed = True
                    raise OSError("transport")

                return self.inner(cmd, **kwargs)

        inner = _RecordingRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#7)"}})])
        runner = _BoomOnce(inner)
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 0
        payload = json.loads(inner.inputs[0] or "{}")
        assert "commit_message" not in payload, payload

    def test_draft_pr_refused(self):
        problems = check_pr({"state": "open", "mergeable": True, "draft": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}, expect_head = "a" * 40)
        assert any("draft" in p for p in problems)

class test_round4_regressions:
    """Closure-round-A findings."""

    def _pr(self):
        # body 的 head= 与载荷同树（join 交叉校验）
        record = re.sub(r"head=[0-9a-f]+", "head=" + ("b" * 13), GOOD_RECORD)
        return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + record, "head": {"sha": "b" * 40}, "base": {"ref": "master"}}

    def test_empty_expect_head_is_refused_not_ignored(self):
        # The exact failure the gate exists to prevent: an empty pin must not
        # silently switch the reviewed-head check off.
        problems = check_pr(self._pr(), "")
        assert any("no reviewed head" in p for p in problems), problems

    def test_too_short_expect_head_is_refused(self):
        problems = check_pr(self._pr(), "bb")
        assert any("shorter than" in p for p in problems), problems

    def test_merge_lane_never_puts_with_an_empty_pin(self):
        runner = _FakeRunner([(200, self._pr())])
        assert _gate("o/r", 1, "", allow_cjk = False, do_merge = True, runner = runner) == 1
        # The gate reads three things before it can act: the PR payload, the
        # comment gate's diff, and the artifact gate's file list. "One payload
        # read" is therefore about /pulls/<n> ALONE — MUT:payload-read-count,
        # where counting every call instead reads 3 (payload + diff + files).
        json_reads = [c for c in runner.calls if c[-1].endswith("/pulls/1")]
        assert len(json_reads) == 1, "an unverified head must never reach the merge PUT"
        assert not any("merge" in " ".join(c) for c in runner.calls)

    def test_launcher_codes_are_not_http(self):
        from celestia_devtools.vcs.pr_gate import _failure_detail

        for code in (126, 127):  # both shell launcher codes sit inside the HTTP range
            detail = _failure_detail(code, {}, "gh: launcher failure")
            assert "http=" not in detail, detail
            assert f"exit {code}" in detail, detail

        assert "http=404" in _failure_detail(404, {"message": "Not Found"}, "")
        assert "http=500" in _failure_detail(500, {}, "")

    def test_transport_retry_is_pinned(self, capsys):
        # Two failed reads must actually issue two GETs and say so.
        runner = _FakeRunner([
            (200, self._pr()),
            (200, {"merged": True, "sha": "c" * 40}),
            (500, {}),
            (500, {})
        ])
        assert _gate("o/r", 1, "b" * 40, allow_cjk = False, do_merge = True, runner = runner) == 2
        # The readback is the commits GET that names the squash SHA; the trailer
        # read before the PUT names the PR instead and is not a readback.
        commit_calls = [c for c in runner.calls if "/commits/c" in " ".join(c)]
        assert len(commit_calls) == 2, commit_calls
        assert "(2 attempt(s))" in capsys.readouterr().out

    def test_one_attempt_is_reported_truthfully(self, capsys):
        runner = _FakeRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {}})])
        assert _gate("o/r", 1, "b" * 40, allow_cjk = False, do_merge = True, runner = runner) == 2
        assert "(1 attempt(s))" in capsys.readouterr().out

class test_round6_regressions:
    """Closure-round-C findings: CLI contract and status-path pins."""

    def test_check_without_expect_head_is_an_argparse_error(self):
        # The documented-but-impossible head-less form must fail at the CLI
        # boundary (rc 2), not silently reach the gate and fail there.
        from celestia_devtools.vcs.pr_gate import main

        try:
            main(["check", "--repo", "o/r", "--pr", "1"])
        except SystemExit as exc:
            assert exc.code == 2
        else:  # pragma: no cover - the assertion is the point
            raise AssertionError("check without --expect-head must exit 2")

    def test_merge_lane_also_requires_the_pin(self):
        from celestia_devtools.vcs.pr_gate import main

        try:
            main(["merge", "--repo", "o/r", "--pr", "1"])
        except SystemExit as exc:
            assert exc.code == 2
        else:  # pragma: no cover
            raise AssertionError("merge without --expect-head must exit 2")

    def test_non_2xx_status_surfaces_as_http(self, capsys):
        # The non-2xx half of the header parsing was unpinned: neutralising the
        # regex fell back to gh's exit code and reported a 404 as a transport
        # failure.
        runner = _FakeRunner([(404, {"message": "Not Found"})])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        err = capsys.readouterr().err
        assert "http=404" in err, err
        assert "transport failure" not in err, err

    def test_bare_one_digit_reference_is_accepted(self):
        # Documented carve-out: a bare "#1" reads as an ordinary reference,
        # while a bare two-digit reference is still refused.
        assert title_problems("✨ Fix the #1 crash in the parser.") == []
        assert title_problems("✨ Fix the #12 crash in the parser.")

class test_post_check_push:
    """A push landing between the GET and the PUT must not merge."""

    def _pr(self):
        return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}

    def test_moved_head_is_a_409_not_a_silent_merge(self, capsys):
        runner = _RecordingRunner([(200, self._pr()), (409, {"message": "Head branch was modified. Review and try the merge again."})])
        assert _gate("o/r", 7, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 1
        assert "http=409" in capsys.readouterr().err

class test_zwj_gitmoji:
    """The zero-width strip must not break ZWJ-sequence gitmojis — but a ZWJ
    outside a whitelist sequence is still stripped (no smuggling)."""

    def test_zwj_sequence_gitmoji_accepted(self):
        fixture = "\U0001f9d1\u200d\U0001f4bb Add the pair-programming banner to the console."
        assert title_problems(fixture) == []

    def test_zwj_inside_version_word_still_caught(self):
        fixture = "✨ Extend the support matrix for v\u200d2 clients before the cut."
        assert title_problems(fixture), fixture

    def test_zwj_inside_banned_word_still_caught(self):
        fixture = "✨ Pr\u200dobe the parser crash handling before the cut."
        assert any("probe/placeholder" in p for p in title_problems(fixture)), fixture

    def test_zwj_inside_colon_prefix_still_caught(self):
        fixture = "✨ Fix\u200d: the parser crash handling before the cut."
        assert title_problems(fixture), fixture

    def test_protection_is_scoped_to_the_sequence(self):
        # Protection covers the whitelist sequence only: the SAME title with a
        # lone ZWJ inside a version word must still be stripped and caught.
        fixture = (
            "\U0001f9d1\u200d\U0001f4bb Extend the support matrix for v\u200d2 "
            "clients before the cut."
        )
        assert any("version word" in p for p in title_problems(fixture)), fixture

    def test_a_semver_like_tag_is_not_a_version_word(self):
        """AGENTS keeps external facts of record verbatim — a git tag is one.

        A release pin PR legitimately reads "…at v0.3.37.". The original
        pattern refused it, which sent three same-day pin PRs into a
        rename-then-merge dance whose squash subject then carried the OLD
        title anyway (2026-11-30). MUT:tag-title-allowed — reverting the
        negative lookahead reds every case in this test.
        """

        for fixture in ("⬆️ Pin the lagrange sources at v0.3.37.", "⬆️ Move the baseline to v1.2.", "⬆️ Keep the matrix on v0.55.518.", "⬆️ Pin at v0.3.37-alpha today."):
            assert not any("version word" in p for p in title_problems(fixture)), fixture

    def test_the_dotted_exemption_is_context_blind_by_design(self):
        r"""A dotted form passes wherever it appears — a recorded trade-off.

        MUT:tag-title-allowed — reverting `_VERSION_MID_RE` to the bare
        `\bv\s?\d+\b` reds this test (the three admitted forms become
        refused again); verified both directions.

        Telling "…at v0.3.37." apart from "Adopt the v2.1 client protocol"
        needs context this one-line title gate does not have. The loss is real
        but bounded: PR titles only, and the ban's write surface (plans / code
        / receipts) is untouched by this gate.
        comment-gate-ok: the trade-off is pinned by the three fixtures below, and
        MUT:tag-title-allowed (above) is the mutation that reds this test.
        """

        for fixture in ("✨ Adopt the v2.1 client protocol now.", "✨ Add version v2.0 to the protocol.", "✨ Adopt the v2.0 plan for clients now."):
            assert not any("version word" in p for p in title_problems(fixture)), fixture

    def test_a_bare_version_word_is_still_refused(self):
        # The rule's original target keeps biting in both positions: the
        # exempted shape is a DOTTED version, not any number after a "v".
        for fixture in (
            "✨ Add v2 support for the new client.",
            "✨ Ship v12 behind the flag.",
            "✨ The v3 path lands now."
        ):
            assert any("version word" in p for p in title_problems(fixture)), fixture

    def test_leading_zwsp_is_stripped_not_fatal(self):
        # A stray leading ZWSP is noise; after the strip the title is compliant.
        fixture = "\u200b\U0001f9d1\u200d\U0001f4bb Add the pair-programming banner."
        assert title_problems(fixture) == []

#: Version-word refusal, as a table (L14484).  Two columns, because this gate's
#: only failure modes are both silent: a REFUSED title blocks a merge that
#: should land, and an ADMITTED one lets a banned word into the squash subject.
#: The original pattern started at `\b`, and `\b` holds between `/` and `v` (a
#: slash is not a word character), so every title naming a route was refused —
#: #636 was blocked by exactly this.  The lookbehind excludes a `v` that
#: continues a word or a path segment, so `-v2`, ` v3` and a bare `v2` still bite.
#:
#: Each row is the word ALONE after the emoji ("✨Ship {word}."), so the
#: character the lookbehind sees in front of the `v` is the space after "Ship"
#: unless the row itself supplies one (a `/`, a `.`, a `#`).
_VERSION_WORD_REFUSED = (("bare", "v2"), ("bare spaced", "v 2"), ("bare two-digit", "v12"), ("mid-sentence", "fix v1 bug"), ("uppercase", "V2"), ("hash-attached (no space)", "#v2"), ("sentinel (a PR number, then a space)", "#636 v2"), ("second of two", "upgrades v2 to v3"), ("after a hyphen", "over-v2"), ("after a colon", "v1: stub"))
_VERSION_WORD_ADMITTED = (("route", "/v1/responses"), ("route", "/v2/api"), ("nested route", "docs/v3/readme"), ("beta route", "api/v1beta"), ("semver (tag exemption)", "v1.2.3"), ("dot-prefixed file", "session.v4.jsonl"))

def _version_problems(word: str) -> list[str]:
    # Only the version-word entry: every other refusal has its own tests, and
    # folding them in would make this table red for an unrelated reason.
    return [p for p in title_problems(f"\u2728Ship {word}.") if "version word" in p]

def _version_ids(rows) -> list[str]:
    return [row[0] for row in rows]

class test_version_word_route_names:
    r"""A path segment is not a version word, and a version word still is (L14484).

    The `hash-attached` row is what pins "the lookbehind must not exclude `#`":
    in `#v2` the `v` sits DIRECTLY after the number sign, so the lookbehind sees
    `#`, and an exclusion set containing it would admit the word. The `sentinel`
    row cannot pin that, and I first mistook it for the pin: in `#636 v2` the
    `v` follows a SPACE (the old boundary sits between the space and the `v`),
    so the lookbehind sees a space and adding `#` to the set changes nothing
    there. Both rows stay — one pins the character class, the other pins that a
    PR number followed by a version word is still refused.

    Two of the `admitted` rows (`semver`, `beta route`) already passed before
    the fix: `v1.2.3` is exempt by the dotted-token rule, and `api/v1beta` has
    no word boundary after the digits (`finditer` finds zero matches for both
    under BOTH patterns, so neither row is vacuous). They stay as the pins that
    the fix must not break those two exemptions.

    MUT:route-segment-skip — four directions, each measured against its own
    rows (counts are `failed` from a `-k test_version_word_route_names` run):
    reverting to a bare `\\bv` start fails the five rows naming a path or file
    segment (route, route, nested route, dot-prefixed file, end-to-end);
    dropping the lookbehind fails those same five and no `refused` row, since a
    lookbehind can only ever ADD refusals; adding `#` to the lookbehind fails
    exactly `hash-attached`; removing `.` from it fails the dot-prefixed file
    and the end-to-end rows.
    comment-gate-ok: the paragraph above records which rows were ALREADY green,
    so that a reader does not mistake them for evidence of the defect; the
    behaviour itself is asserted in the tests below, not claimed here.
    """

    @pytest.mark.parametrize("label,word", _VERSION_WORD_REFUSED, ids = _version_ids(_VERSION_WORD_REFUSED))
    def test_a_version_word_is_still_refused(self, label, word):
        assert _version_problems(word), f"\u2728Ship {word}."

    @pytest.mark.parametrize("label,word", _VERSION_WORD_ADMITTED, ids = _version_ids(_VERSION_WORD_ADMITTED))
    def test_a_path_segment_is_not_a_version_word(self, label, word):
        assert _version_problems(word) == [], f"\u2728Ship {word}."

    def test_the_reported_shape_passes_end_to_end(self):
        # The whole refusal list, not just the version-word entry: a real title
        # must come out COMPLETELY clean, because a second refusal (a banned
        # word, a self-PR-reference, ...) would block the merge just the same.
        #
        # Both fixtures carry a path segment AND (the second one) a dotted file
        # name, i.e. the two characters the lookbehind excludes. One all-slash
        # fixture would not be enough: every `v` in it follows a `/`, so a
        # lookbehind that wrongly excluded more than `/` (or that excluded only
        # `/` and missed `.`) could still come out green here.
        fixtures = ("✨ Route the proxy through /v1/responses before the cut.", "✨ Compress the session trail to session.v4.jsonl.zstd for the archive.")

        for fixture in fixtures:
            assert title_problems(fixture) == [], fixture

class test_l910_residue:
    """The three latent items recorded as L910 — closed."""

    def test_two_zwj_emojis_stay_distinct(self, monkeypatch):
        # L910①: the sentinel scheme mapped every parked sequence back onto the
        # LONGEST one, so a second whitelist entry would have collapsed them.
        # Splitting needs no placeholder, so distinctness is structural — this
        # pins it with a synthetic two-sequence whitelist.
        from celestia_devtools.vcs import pr_gate

        first = "\U0001f9d1\u200d\U0001f4bb"   # 🧑‍💻
        second = "\U0001f468\u200d\U0001f4bb"  # 👨‍💻 (not in the real whitelist)
        monkeypatch.setattr(pr_gate, "_ZWJ_EMOJIS", ())
        monkeypatch.setattr(pr_gate, "_ZWJ_SPLIT_RE", None)
        monkeypatch.setattr("celestia_devtools.vcs.commit_msg.GITMOJI_WHITELIST", frozenset({first, second}), raising = True)
        normalised = pr_gate._normalise_title(f"{first} and {second} both work.")
        assert (first in normalised) and (second in normalised), normalised
        assert normalised.count("\u200d") == 2, normalised

    def test_no_placeholder_character_is_ever_written(self):
        # L910②: the old design rewrote a pre-existing U+E000 into a gitmoji,
        # so the guard lived only in the caller.  There is no placeholder any
        # more; assert a U+E000 survives normalisation untouched (the refusal
        # happens in title_problems, on the raw title).
        from celestia_devtools.vcs.pr_gate import _normalise_title

        assert "\ue000" in _normalise_title("\ue000Add the banner for the console users now.")

    def test_private_use_refused_at_any_position(self):
        # L910②(behaviour): the refusal is what protects the subject line.
        for fixture in (
            "\ue000\u2728 Add the pair-programming banner to the console.",
            "\ue000Add the pair-programming banner to the console.",
            "\u2728 Add the \ue000 banner for the console users now.",
            "\u2728\ue000 Add the pair-programming banner to the console."
        ):
            problems = title_problems(fixture)
            assert any("private-use" in p for p in problems), (fixture, problems)

    def test_supplementary_private_use_planes_refused(self):
        # U+F0000 (supplementary PUA-A) is invisible too.
        problems = title_problems("\U000f0000\u2728 Add the banner for the console users now.")
        assert any("private-use" in p for p in problems), problems

    def test_docstring_documents_the_strip(self):
        # L910③: the module docstring must name the private-use refusal and the
        # ZWJ survival, i.e. the two behaviours a reader of check 3 needs.
        from celestia_devtools.vcs import pr_gate

        doc = pr_gate.__doc__ or ""
        assert "private-use" in doc, doc[:200]
        assert "ZWJ" in doc

    def test_clearing_the_emoji_cache_forces_a_rebuild(self, monkeypatch):
        # L910④: the two globals are the cache, so clearing one alone must not
        # leave a stale regex in place (the sentinel-era trap).
        from celestia_devtools.vcs import pr_gate

        monkeypatch.setattr(pr_gate, "_ZWJ_EMOJIS", ())
        monkeypatch.setattr(pr_gate, "_ZWJ_SPLIT_RE", None)
        assert pr_gate._zwj_splitter() is not None
        assert pr_gate._ZWJ_EMOJIS, "first call must fill the cache"
        # Clear ONLY the tuple (the regex stays warm): the old guard keyed on
        # the regex alone and would have kept serving the stale pair.
        monkeypatch.setattr(pr_gate, "_ZWJ_EMOJIS", ())
        pr_gate._zwj_splitter()
        assert pr_gate._ZWJ_EMOJIS, "clearing the tuple must force a rebuild"

    def test_strip_set_is_documented_precisely(self):
        # L910③: the docstring must not claim every zero-width character is
        # stripped — only the four in the strip set.
        from celestia_devtools.vcs import pr_gate

        doc = pr_gate.__doc__ or ""
        assert "U+200B/200C/200D/FEFF" in doc, doc[:300]

# ── recorded-exception waivers (2026-11-21 user ruling) ────────────────────
#
# The waiver exists for one deadlock: code and gates green, every review finding
# fixed, but the record's HISTORY carries an S1 (so the structural lane's
# S0=S1=0 fails) and the c3 streak cannot be rebuilt without re-running rounds
# the budget already rejected.  Its whole value is that it is AUDITABLE and
# NARROW: a signed, PR-and-head-scoped file that suppresses exactly one refusal.
# These tests are therefore mostly negatives — a waiver that does not match must
# never authorise a merge.
C3_ZERO_RECORD = (
    "verify: rounds=6 clean=0 S0=0 S1=1 S2=6 S3=26 gates=6 hardcap=yes "
    "budget=exhausted@3 head=aaaaaaaaaaaaa c3=0"
)

def _waiver_text(head = "a" * 40, pr = 1, repo = "r", *, basis = None, signed = "signed: lead 2026-11-21", decl = "c3-not-fabricated: yes"):
    return f"# pr-merge waiver — celestia-island/{repo} #{pr}\n" f"pr: {pr}\n" f"head: {head}\n" f"basis: {basis if basis is not None else 'eleven review rounds, every finding cleared, gates green on this SHA'}\n" f"{decl}\n" f"{signed}\n"

class test_waiver_validation:
    def _write(self, tmp_path, name, text):
        alerts = tmp_path / "_alerts"
        alerts.mkdir(exist_ok = True)
        path = alerts / name
        path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return path

    def test_matching_waiver_is_accepted(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text())
        grant, problems = read_waiver(path, repo = "celestia-island/r", pr = 1, head = "a" * 40)
        assert problems == []
        assert grant is not None
        assert grant.signed == "2026-11-21"
        assert grant.pr == 1

    def test_head_prefix_is_accepted(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(head = "a" * 12))
        grant, problems = read_waiver(path, repo = "celestia-island/r", pr = 1, head = "a" * 40)
        assert (problems == []) and (grant is not None)

    def test_waiver_outside_the_alerts_directory_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = tmp_path / "pr-merge-waiver-r-1.md"
        path.write_text(_waiver_text(), encoding = "utf-8")
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("'_alerts' directory" in p for p in problems)

    def test_non_utf8_waiver_is_refused_not_crashed(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", b"\xff\xfe\x80 not utf-8")
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("unreadable" in p for p in problems)

    def test_zero_width_basis_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(basis = "\u200b" * 60))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("at least" in p for p in problems)

    def test_impossible_signoff_date_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(signed = "signed: lead 2026-02-30"))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("not a real date" in p for p in problems)

    def test_decorated_pr_number_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text().replace("pr: 1", "pr: #1"))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("does not match #1" in p for p in problems)

    def test_missing_file_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        grant, problems = read_waiver(tmp_path / "pr-merge-waiver-r-1.md", repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("not a readable file" in p for p in problems)

    def test_wrong_filename_shape_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "waiver.md", _waiver_text())
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("name must be" in p for p in problems)

    def test_wrong_repo_in_filename_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-other-1.md", _waiver_text())
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("names repo" in p for p in problems)

    def test_wrong_pr_in_filename_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-2.md", _waiver_text(pr = 2))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("names PR 2" in p for p in problems)

    def test_pr_field_mismatch_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        text = _waiver_text().replace("pr: 1", "pr: 7")
        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", text)
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("does not match #1" in p for p in problems)

    def test_missing_pr_line_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        text = _waiver_text().replace("pr: 1\n", "")
        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", text)
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("missing a `pr:`" in p for p in problems)

    def test_head_mismatch_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(head = "b" * 40))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("does not match the PR head" in p for p in problems)

    def test_head_that_is_not_a_sha_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(head = "HEAD"))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("is not a commit SHA" in p for p in problems)

    def test_payload_without_head_cannot_be_covered(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text())
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "")
        assert (grant is None) and any("no head SHA to match" in p for p in problems)

    def test_thin_basis_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(basis = "trust me"))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any(("at least" in p) and ("characters" in p) for p in problems)

    def test_missing_c3_declaration_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        text = _waiver_text().replace("c3-not-fabricated: yes\n", "")
        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", text)
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("c3-not-fabricated" in p for p in problems)

    def test_declaring_a_fabricated_c3_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(decl = "c3-not-fabricated: no"))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("may not bless a fabricated c3" in p for p in problems)

    def test_missing_signoff_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        text = _waiver_text(signed = "")
        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", text)
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("sign-off line" in p for p in problems)

    def test_signoff_by_someone_else_is_refused(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(signed = "signed: alice 2026-11-21"))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("sign-off line" in p for p in problems)

    def test_signoff_needs_a_date(self, tmp_path):
        from celestia_devtools.vcs.pr_gate import read_waiver

        path = self._write(tmp_path, "pr-merge-waiver-r-1.md", _waiver_text(signed = "signed: lead"))
        grant, problems = read_waiver(path, repo = "o/r", pr = 1, head = "a" * 40)
        assert (grant is None) and any("sign-off line" in p for p in problems)

class test_waivable_split:
    def test_only_the_c3_floor_is_waivable(self):
        from celestia_devtools.vcs.pr_gate import split_waivable

        blocking, waivable = split_waivable(["verify record c3=0 < 3", "no reviewed head SHA supplied — the closing verification is unverified", "verify record rounds=6 < max(4, c3+1)", "PR title reads as a probe/placeholder"])
        assert waivable == ["verify record c3=0 < 3"]
        assert len(blocking) == 3

    def test_other_verify_refusals_are_not_waivable(self):
        from celestia_devtools.vcs.pr_gate import split_waivable

        blocking, waivable = split_waivable(["structural exemption needs S0=S1=0 (unfixed reds never exempt)"])
        assert (waivable == []) and (len(blocking) == 1)

class test_waiver_merge_path:
    def _pr(self, *, title = GOOD_TITLE, head = "a" * 40, body = GOOD_BODY + "\n" + C3_ZERO_RECORD):
        return {"state": "open", "mergeable": True, "title": title, "body": body, "head": {"sha": head}, "base": {"ref": "master"}}

    def _waiver(self, tmp_path, *, head = None, name = "pr-merge-waiver-r-1.md", **kwargs):
        alerts = tmp_path / "_alerts"
        alerts.mkdir(exist_ok = True)
        path = alerts / name
        path.write_text(_waiver_text(head = head or ("a" * 40), **kwargs), encoding = "utf-8")
        return path

    def test_c3_zero_is_refused_without_a_waiver(self, capsys):
        runner = _FakeRunner([(200, self._pr())])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner) == 1
        assert "c3=0 < 3" in capsys.readouterr().err
        assert _writes(runner) == [], "a refused gate must not reach the merge PUT"

    def test_matching_waiver_unblocks_check_mode(self, tmp_path, capsys):
        runner = _FakeRunner([(200, self._pr())])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner, waiver = self._waiver(tmp_path))
        assert rc == 0
        out = capsys.readouterr().out
        assert ("🔓 waiver" in out) and ("c3=0 < 3" in out)

    def test_matching_waiver_unblocks_the_merge(self, tmp_path, capsys):
        runner = _FakeRunner([(200, self._pr()), (200, {"merged": True, "sha": "c" * 40}), (200, {"commit": {"message": f"{GOOD_TITLE} (#1)\n\nbody"}})])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner, waiver = self._waiver(tmp_path))
        assert rc == 0
        assert "merged subject verified" in capsys.readouterr().out
        assert len(_writes(runner)) == 1

    def test_waiver_does_not_excuse_a_bad_title(self, tmp_path, capsys):
        runner = _FakeRunner([(200, self._pr(title = "probe-x (#2758)"))])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner, waiver = self._waiver(tmp_path))
        assert rc == 1
        assert _writes(runner) == []
        assert "probe" in capsys.readouterr().err

    def test_waiver_does_not_excuse_a_moved_head(self, tmp_path):
        runner = _FakeRunner([(200, self._pr(head = "b" * 40))])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner, waiver = self._waiver(tmp_path))
        assert rc == 1
        assert _writes(runner) == []

    def test_waiver_for_another_commit_is_refused(self, tmp_path, capsys):
        runner = _FakeRunner([(200, self._pr())])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner, waiver = self._waiver(tmp_path, head = "b" * 40))
        assert rc == 1
        assert "does not cover this merge" in capsys.readouterr().err
        assert _writes(runner) == []

    def test_unsigned_waiver_is_refused(self, tmp_path):
        runner = _FakeRunner([(200, self._pr())])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner, waiver = self._waiver(tmp_path, signed = ""))
        assert (rc == 1) and (len(runner.calls) == 1)

    def test_waiver_for_another_pr_is_refused(self, tmp_path):
        runner = _FakeRunner([(200, self._pr())])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = True, runner = runner, waiver = self._waiver(tmp_path, name = "pr-merge-waiver-r-2.md", pr = 2))
        assert (rc == 1) and (len(runner.calls) == 1)

    def test_a_clean_record_still_passes_without_a_waiver(self):
        runner = _FakeRunner([(200, self._pr(body = GOOD_BODY + GOOD_RECORD))])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0

    def test_cli_accepts_the_waiver_flag(self, tmp_path, monkeypatch, capsys):
        from celestia_devtools.vcs import pr_gate

        seen: dict = {}

        def fake_gate(repo, pr, expect_head, **kwargs):
            seen.update(kwargs)
            return 0

        monkeypatch.setattr(pr_gate, "_gate", fake_gate)
        waiver = self._waiver(tmp_path)
        rc = pr_gate.main(["merge", "--repo", "o/r", "--pr", "1", "--expect-head", "a" * 40, "--waiver", str(waiver)])
        assert rc == 0
        assert seen["waiver"] == str(waiver)
        assert seen["do_merge"] is True

# ── comment gate (phase 4, first cut) ────────────────────────────────────────
#
# The behaviour-claim scanner lives in `celestia_devtools.lint.comment_gate`;
# what these tests pin is the PLUMBING and the waiver reach:
#
#   * a claim in an added test-comment line refuses the merge;
#   * `--waiver` does NOT reach it (the signed file's one waivable refusal
#     stays `verify record c3 < 3`) — the mutation control for that claim is
#     "remove the category guard and the --waiver run goes green";
#   * the PR-body `comment-gate-waiver: <reason>` entry is the only exception,
#     it is announced, and a malformed entry is refused rather than ignored;
#   * a PR that touches no test file skips the check (announced, not silent) and
#     a PR whose file list cannot be read refuses BLIND.
COMMENT_CLAIM_PATCH = "@@ -1,0 +1,2 @@\n+// measured: this pin catches the reload\n+expect(1).toBe(1);\n"
COMMENT_ANCHORED_PATCH = "@@ -1,0 +1,3 @@\n+// measured: this pin catches the reload\n+expect(1).toBe(1);\n+// MUT: reload-dropped\n"
COMMENT_ROW_PATCH = "@@ -1,0 +1,2 @@\n+// | mutation | drop the reload | 1 green |\n+// measured: this catches it\n"

class diff_runner(_FakeRunner):
    """A gh stub that answers the PR payload and the PR unified diff.

    The comment gate reads ``/pulls/<n>`` twice: once as JSON (title, body,
    head, state) and once as ``application/vnd.github.diff``. The stub keys on
    the Accept header, because a gate that dropped the media type would get the
    JSON body back as a "diff", find no test path in it, and pass — the exact
    silent-green shape this harness exists to catch.
    """

    def __init__(self, pr, diff, *, diff_status = 200, files = None):
        self.pr = pr
        self.diff = diff
        self.diff_status = diff_status
        #: What ``/pulls/<n>/files`` answers. Defaulting it to the diff's own
        #: path keeps a caller that does not care consistent — MUT:files-default.
        self.files = files if files is not None else [line.split(" b/")[-1] for line in diff.splitlines() if line.startswith("diff --git")]
        super().__init__([])

    def __call__(self, cmd, **kwargs):
        argv = [str(part) for part in cmd]
        accepted = ""

        for index, part in enumerate(argv):
            if (part == "-H") and ((index + 1) < len(argv)):
                accepted = argv[index + 1]

        self.calls.append(tuple(argv))
        wants_diff = "vnd.github.diff" in accepted

        class _P:
            returncode = 0
            stdout = ""
            stderr = ""

        joined = " ".join(argv)

        if "/files" in joined:
            # The artifact gate asks which paths a PR touches, NOT which patch
            # lines it changes: a PR can regenerate bindings without editing the
            # WIT, and that is exactly the drift this gate looks for.
            status, body = 200, [{"filename": path} for path in self.files]
        elif wants_diff and ("/pulls/" in joined):
            status, body = self.diff_status, self.diff
        elif "/pulls/" in joined:
            status, body = 200, self.pr
        else:
            return super().__call__(cmd, **kwargs)

        probe = _P()
        probe.returncode = 0 if status < 400 else 1
        rendered = body if isinstance(body, str) else json.dumps(body)
        probe.stdout = f"HTTP/2.0 {status} OK\n\n" + rendered
        return probe

def _diff_for(patch: str, filename: str = "packages/vue/src/useHighlight.test.ts") -> str:
    return f"diff --git a/{filename} b/{filename}\n--- a/{filename}\n+++ b/{filename}\n{patch}"

def _repo_with_change(tmp_path: Path, path: str, before: str, after: str) -> tuple[Path, str, str]:
    """A throwaway repository whose two commits give ``(repo, head, real diff)``.

    The merge-chain cases that must make the gate JUDGE a Python diff (rather
    than refuse it for want of a checkout) need a tree that contains the PR
    head: the docstring state lives in the WHOLE file. ``git diff`` also means
    every hunk header and line number is real, which a hand-written patch
    cannot promise — tests/test_comment_gate.py has the scanner-level helper of
    the same name, and this is its merge-chain twin.
    """
    repo = tmp_path / "repo"
    module = repo / path
    module.parent.mkdir(parents = True, exist_ok = True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check = True, capture_output = True)

    # A throwaway tree under /tmp is still inside the workspace's hook scope.
    for key, value in (("core.hooksPath", "/dev/null"), ("user.email", "gate@example.invalid"), ("user.name", "gate")):
        subprocess.run(["git", "-C", str(repo), "config", key, value], check = True, capture_output = True)

    for text, message in ((before, "base"), (after, "change")):
        module.write_text(text, encoding = "utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", message], check = True, capture_output = True)

    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check = True, capture_output = True, encoding = "utf-8").stdout.strip()
    diff = subprocess.run(["git", "-C", str(repo), "diff", "-U3", "--no-color", "HEAD~1", "HEAD"], check = True, capture_output = True, encoding = "utf-8").stdout

    return repo, head, diff

def _comment_gate_refusal(diff: str) -> str:
    """The first comment-gate problem string the real scanner yields for this diff."""
    report = comment_gate.check_diff(diff)
    assert report.problems, report
    return report.problems[0]

def _comment_pr(patch: str, filename: str = "packages/vue/src/useHighlight.test.ts", body: str | None = None, **overrides):
    pr = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": body if body is not None else GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}
    pr.update(overrides)
    return pr, _diff_for(patch, filename)

#: A hunk that starts at line 200 — the shape almost every real PR has, and the
#: one a hunk-only scan refuses with "line 1 is not shown by the patch".
_FAR_HUNK_TS = "@@ -200,0 +200,3 @@\n+// measured: this pin catches the reload\n+expect(1).toBe(1);\n+// MUT: reload-dropped\n"
_FAR_HUNK_PY = "@@ -200,0 +200,3 @@\n+# measured: this pin catches the reload\n+x = 1\n+# MUT: reload-dropped\n"

class test_comment_gate_reads_the_file_behind_the_diff:
    """The merge chain must hand the scanner the checkout and the PR head.

    Round 4 found the seam this class exists for: `comment_gate_problems` called
    `check_diff(diff_text)` with no `root`/`rev`, so the scanner could not read
    the file text — and a diff whose first hunk starts past line 1 was refused
    with "line 1 is not shown by the patch". That refusal is language-agnostic
    (it fires for `.ts` exactly as for `.py`), so on the merge chain it would
    have refused almost every PR in the family.

    25 existing tests call `check_diff` directly, which is why the hole was
    invisible: they exercise the scanner, not the plumbing. These cases go
    through `comment_gate_problems`, the function the merge gate actually calls.
    """

    def test_a_hunk_starting_past_line_one_is_judged_not_refused(self, tmp_path, monkeypatch):
        """The S0 shape, through the plumbing the merge gate uses.

        A real repository whose HEAD holds the test files, and the PR head is
        that commit — exactly what production passes (`payload.head.sha`). The
        fixture must be a REAL commit: with an unresolvable head the scanner
        cannot read the file text and refuses, which is correct behaviour but
        would make this case test nothing.
        """
        repo = tmp_path / "repo"
        files = {"packages/vue/src/far.test.ts": "\n".join("x" for _ in range(220)) + "\n", "tests/test_far.py": "\n".join("x = 1" for _ in range(220)) + "\n"}

        for path, text in files.items():
            target = repo / path
            target.parent.mkdir(parents = True, exist_ok = True)
            target.write_text(text, encoding = "utf-8")

        subprocess.run(["git", "-C", str(repo), "init", "-q"], check = True, capture_output = True)

        for key, value in (("core.hooksPath", "/dev/null"), ("user.email", "gate@example.invalid"), ("user.name", "gate")):
            subprocess.run(["git", "-C", str(repo), "config", key, value], check = True, capture_output = True)

        subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "heads"], check = True, capture_output = True)
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check = True, capture_output = True, encoding = "utf-8").stdout.strip()
        # The gate resolves its checkout from the working DIRECTORY (not from
        # `CELESTIA_ARTIFACT_ROOT`, which belongs to the artifact gate), so the
        # case runs from the throwaway repository it built.
        monkeypatch.chdir(repo)

        for patch, filename in ((_FAR_HUNK_TS, "packages/vue/src/far.test.ts"), (_FAR_HUNK_PY, "tests/test_far.py")):
            pr, diff = _comment_pr(patch, filename = filename)
            problems = pr_gate_module.comment_gate_problems("o/r", 1, head, runner = diff_runner(pr, diff))
            assert not any("is not shown by the patch" in problem for problem in problems), (filename, problems)

    def test_an_unanchored_claim_far_down_the_file_is_still_caught(self):
        """The control: refusing stopped, judging did not.

        A TS file, so the "checkout must contain the PR head" rule does not
        apply (a JS/TS comment cannot span hunks, so no file text is needed) —
        which is exactly why a stub head is honest here. The Python equivalent
        of this case is `test_a_hunk_starting_past_line_one_is_judged_not_refused`,
        which uses a real repository and that repository's real head.
        """
        patch = "@@ -200,0 +200,2 @@\n+// measured: this pin catches the reload\n+expect(1).toBe(1);\n"
        pr, diff = _comment_pr(patch, filename = "packages/vue/src/far.test.ts")
        problems = pr_gate_module.comment_gate_problems("o/r", 1, "a" * 40, runner = diff_runner(pr, diff))
        assert any(("useHighlight" not in problem) and ("far.test.ts:200" in problem) for problem in problems), problems

    def test_a_checkout_without_the_pr_head_is_refused_for_python(self, tmp_path, monkeypatch):
        """Round 4's fail-open: a tree that lacks ``head`` would certify another commit's text.

        Reading file text from a checkout that does not contain the PR head
        silently erases every "state unknowable" refusal — the gate goes green
        on files it never read. For a diff holding a Python test file (the only
        kind whose state needs the text) that is a refusal, never a fallback.
        MUT: no-head-checkout-refuses -- passing `required = False` instead of `required = needs_file_text` to _comment_gate_root reds this test, the resolver's "does not contain that commit" refusal is never produced.
        """
        repo = tmp_path / "repo"
        repo.mkdir()

        for command in (["git", "-C", str(repo), "init", "-q"], ["git", "-C", str(repo), "config", "core.hooksPath", "/dev/null"], ["git", "-C", str(repo), "config", "user.email", "g@example.invalid"], ["git", "-C", str(repo), "config", "user.name", "g"]):
            subprocess.run(command, check = True, capture_output = True)

        (repo / "f.txt").write_text("x\n", encoding = "utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
        monkeypatch.chdir(repo)
        patch = "@@ -200,0 +200,2 @@\n+# measured: this pin catches the reload\n+x = 1\n"
        pr, diff = _comment_pr(patch, filename = "tests/test_far.py")
        problems = pr_gate_module.comment_gate_problems("o/r", 1, "a" * 40, runner = diff_runner(pr, diff))
        assert any("does not contain that commit" in problem for problem in problems), problems

    def test_no_checkout_with_a_python_diff_refuses_rather_than_passing(self, tmp_path, monkeypatch):
        """The silent-pass this round found: no checkout must refuse, not return [].

        With no git repository, the resolver produces no problem — and skipping
        the scanner on "no root" then skipped the scanner's OWN hunk-only
        refusal too, so a Python diff was certified by returning an empty list.
        A diff that needs file text cannot be judged without it: that is a
        refusal.
        """
        monkeypatch.chdir(tmp_path)
        # The resolver now names the problem itself instead of returning an empty
        # verdict for the scanner to phrase: a caller outside any repository gets
        # a refusal that says WHERE the resolution looked.
        root, resolver_problems = pr_gate_module._comment_gate_root("a" * 40, required = True)
        assert (root is None) and (len(resolver_problems) > 0), "no checkout with required=True must refuse"
        assert any("no git checkout here" in problem for problem in resolver_problems), resolver_problems
        patch = "@@ -200,0 +200,2 @@\n+# measured: this pin catches the reload\n+x = 1\n"
        pr, diff = _comment_pr(patch, filename = "tests/test_far.py")
        problems = pr_gate_module.comment_gate_problems("o/r", 1, "a" * 40, runner = diff_runner(pr, diff))
        assert problems, "a Python diff with no checkout to read must refuse, not pass"
        assert any("cannot read the file text" in problem for problem in problems), problems

    def test_a_repo_hint_names_the_checkout_the_cwd_lacks(self, tmp_path, monkeypatch):
        """The gate runs from the workspace root: `--repo` names the checkout.

        The operator's historical trap: running the merge gate from the workspace
        root (not a repository) refused every Python-bearing PR with "no git
        checkout here", because the resolver only probed the cwd. The hint is
        resolved FIRST — `celestia-island/tairitsu` names
        `<workspace>/tairitsu` — and the cwd is only the fallback.
        """
        named = tmp_path / "tairitsu"
        named.mkdir()

        for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
            subprocess.run(["git", "-C", str(named), *argv], check = True, capture_output = True)

        (named / "f.py").write_text("x = 1\n", encoding = "utf-8")
        subprocess.run(["git", "-C", str(named), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(named), "commit", "-qm", "x"], check = True, capture_output = True)
        head = subprocess.run(["git", "-C", str(named), "rev-parse", "HEAD"], check = True, capture_output = True, text = True).stdout.strip()

        outside = tmp_path / "outside"
        outside.mkdir()
        monkeypatch.chdir(outside)
        monkeypatch.setattr(pr_gate_module, "_WORKSPACE_ROOT", tmp_path)

        root, problems = pr_gate_module._comment_gate_root(head, required = True, branch = "", repo_hint = "celestia-island/tairitsu")
        assert problems == [], problems
        assert root == str(named.resolve()), root

    def test_a_repo_hint_that_names_nothing_refuses_and_names_what_it_tried(self, tmp_path, monkeypatch):
        # MUT:repo-hint-refusal-names-tries -- removing the "(tried ...)" clause
        # from the refusal, or dropping the hint term from it, reds this test.
        outside = tmp_path / "outside"
        outside.mkdir()
        monkeypatch.chdir(outside)
        monkeypatch.setattr(pr_gate_module, "_WORKSPACE_ROOT", tmp_path)

        root, problems = pr_gate_module._comment_gate_root("a" * 40, required = True, branch = "", repo_hint = "celestia-island/not-here")
        assert (root is None) and (len(problems) > 0), problems
        joined = "\n".join(problems)
        assert "no git checkout here" in joined, joined
        assert ("not-here" in joined) and ("tried" in joined), joined

    def test_the_hint_wins_when_the_cwd_is_also_a_checkout(self, tmp_path, monkeypatch):
        """The ORDER is a contract: the hint candidate is probed FIRST.

        Both candidates are real checkouts here. The hint's checkout holds the
        head; the cwd's does not — so the resolver's choice is observable: with
        hint-first (the documented order) it resolves to the hint's checkout
        and the gate judges; with cwd-first it would land on the cwd repo,
        fail the head check, and refuse instead. Unwiring the order reds this.
        MUT: hint-first-order -- swapping the candidates so cwd is probed first reds this test.
        """
        hinted = tmp_path / "hinted"
        hinted.mkdir()

        for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
            subprocess.run(["git", "-C", str(hinted), *argv], check = True, capture_output = True)

        (hinted / "f.py").write_text("x = 1\n", encoding = "utf-8")
        subprocess.run(["git", "-C", str(hinted), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(hinted), "commit", "-qm", "pr head"], check = True, capture_output = True)
        head = subprocess.run(["git", "-C", str(hinted), "rev-parse", "HEAD"], check = True, capture_output = True, text = True).stdout.strip()

        cwd_repo = tmp_path / "cwd-repo"
        cwd_repo.mkdir()

        for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
            subprocess.run(["git", "-C", str(cwd_repo), *argv], check = True, capture_output = True)

        (cwd_repo / "f.txt").write_text("x\n", encoding = "utf-8")
        subprocess.run(["git", "-C", str(cwd_repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(cwd_repo), "commit", "-qm", "x"], check = True, capture_output = True)
        monkeypatch.chdir(cwd_repo)
        monkeypatch.setattr(pr_gate_module, "_WORKSPACE_ROOT", tmp_path)

        root, problems = pr_gate_module._comment_gate_root(head, required = True, branch = "", repo_hint = "celestia-island/hinted")
        assert problems == [], problems
        # MUT: hint-first-order -- swapping the candidates so cwd is probed first lands the resolver on the cwd repo, fails the head check, and refuses instead of judging.
        assert root == str(hinted.resolve()), root

    def test_a_repo_hint_falls_back_to_the_cwd_when_the_hint_is_elsewhere(self, tmp_path, monkeypatch):
        # The hint names a directory that is not a checkout; the cwd IS one.
        # The resolver must land on the cwd, not refuse.
        named = tmp_path / "empty-named"
        named.mkdir()
        cwd_repo = tmp_path / "cwd-repo"
        cwd_repo.mkdir()

        for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
            subprocess.run(["git", "-C", str(cwd_repo), *argv], check = True, capture_output = True)

        subprocess.run(["git", "-C", str(cwd_repo), "commit", "-qm", "x", "--allow-empty"], check = True, capture_output = True)
        monkeypatch.chdir(cwd_repo)
        monkeypatch.setattr(pr_gate_module, "_WORKSPACE_ROOT", tmp_path)

        root, problems = pr_gate_module._comment_gate_root("HEAD", required = True, branch = "", repo_hint = "o/empty-named")
        assert problems == [], problems
        assert root == str(cwd_repo.resolve()), root

    def test_comment_gate_problems_hands_the_repo_hint_to_the_resolver(self, monkeypatch):
        """The wiring pin for `repo_hint = repo` at the call site.

        The resolver's own resolution behaviour is covered by the three
        repo-hint tests above; THIS pin covers the one line that carries the
        caller's `--repo` into it. Unwiring the call site makes the resolver
        see an empty hint — i.e. exactly the cwd-only behaviour that refused
        every workspace-root invocation before the fix — and this test reds.
        MUT: repo-hint-wiring -- removing repo_hint from the call site reds this test.
        """
        seen: dict = {}

        def spy(head, *, required, branch, repo_hint):
            seen["repo_hint"] = repo_hint

            return None, []

        monkeypatch.setattr(pr_gate_module, "_comment_gate_root", spy)
        pr, diff = _comment_pr(_FAR_HUNK_PY, filename = "tests/test_far.py")
        pr_gate_module.comment_gate_problems("celestia-island/tairitsu", 1, "a" * 40, runner = diff_runner(pr, diff))
        # MUT: repo-hint-wiring -- removing repo_hint from the call site makes the resolver see an empty hint and this assertion reds.
        assert seen.get("repo_hint") == "celestia-island/tairitsu", seen

    def test_no_checkout_with_only_a_ts_diff_does_not_refuse(self, tmp_path, monkeypatch):
        """The other half of the scope: a TS-only diff needs no file text."""
        monkeypatch.chdir(tmp_path)
        patch = "@@ -200,0 +200,2 @@\n+// measured: this pin catches the reload\n+expect(1).toBe(1);\n"
        pr, diff = _comment_pr(patch, filename = "packages/vue/src/far.test.ts")
        problems = pr_gate_module.comment_gate_problems("o/r", 1, "a" * 40, runner = diff_runner(pr, diff))
        assert not any("cannot read the file text" in problem for problem in problems), problems

    def test_the_pr_head_is_taken_from_the_working_checkout(self, tmp_path, monkeypatch):
        """The happy path of the resolver: cwd's toplevel, and its own head resolves."""
        repo = tmp_path / "repo"
        repo.mkdir()

        for command in (["git", "-C", str(repo), "init", "-q"], ["git", "-C", str(repo), "config", "core.hooksPath", "/dev/null"], ["git", "-C", str(repo), "config", "user.email", "g@example.invalid"], ["git", "-C", str(repo), "config", "user.name", "g"]):
            subprocess.run(command, check = True, capture_output = True)

        (repo / "f.txt").write_text("x\n", encoding = "utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check = True, capture_output = True, encoding = "utf-8").stdout.strip()
        monkeypatch.chdir(repo)
        root, problems = pr_gate_module._comment_gate_root(head, required = True)
        assert problems == [], problems
        assert root == str(repo.resolve()), root

def test_only_python_shapes_need_the_file_text():
    """Which paths make the scanner need the whole file.

    A JS/TS comment cannot span hunk boundaries, so a TS-only PR must never be
    blocked by the "checkout must contain the PR head" rule. A Python file can,
    in every spelling — including the case-insensitive and stub-file forms a
    case-sensitive `.endswith('.py')` used to skip.
    MUT: needs-file-text-py-only -- narrowing the path test back to a case-sensitive `.endswith('.py')` reds this truth table, TEST_X.PY and types.pyi go unjudged.
    """

    for path in ("tests/test_x.py", "tests/TEST_X.PY", "tests/types.pyi", "tests\\test_x.py"):
        assert pr_gate_module._needs_file_text(path), path

    for path in ("packages/vue/src/x.test.ts", "tests/test_x.ts", "README.md", "tests/test_x.py/"):
        assert not pr_gate_module._needs_file_text(path), path

def test_an_unusable_head_string_does_not_crash_the_resolver(tmp_path, monkeypatch):
    """A NUL in the head raises ValueError from subprocess, not OSError.

    The head comes from an API payload; a resolver must not propagate an
    exception out of the merge gate for a string it was handed. An unresolvable
    head is a refusal when the text is required, and "no tree" when it is not.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    for command in (["git", "-C", str(repo), "init", "-q"], ["git", "-C", str(repo), "config", "core.hooksPath", "/dev/null"], ["git", "-C", str(repo), "config", "user.email", "g@example.invalid"], ["git", "-C", str(repo), "config", "user.name", "g"]):
        subprocess.run(command, check = True, capture_output = True)

    (repo / "f.txt").write_text("x\n", encoding = "utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
    monkeypatch.chdir(repo)
    root, problems = pr_gate_module._comment_gate_root("HEAD\x00tail", required = True)
    assert root is None, root
    assert any("carries a NUL byte" in problem for problem in problems), problems
    # The unusable head reaches the reader escaped, never as raw bytes.
    # MUT: nul-head-never-raw -- echoing the raw head inside the NUL refusal message reds this test, the no-raw-bytes check below fails.
    assert all("\x00" not in problem for problem in problems), problems
    # Not required: no refusal, and no root either — the scanner is called with
    # `root=None` and judges the hunks, which is complete for a non-Python diff.
    root, problems = pr_gate_module._comment_gate_root("HEAD\x00tail", required = False)
    assert root is None, root
    assert problems == [], problems

def test_the_resolver_ignores_the_artifact_gates_variable(tmp_path, monkeypatch):
    """`CELESTIA_ARTIFACT_ROOT` belongs to the artifact gate, not to this one.

    An earlier revision read it as a hint and fell through to the cwd, which is
    how the two gates came to disagree about one variable (and how 16 cases in
    this file broke). The variable must have no effect here — including when it
    names a directory that is not a checkout at all, the shape its own tests use.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    for command in (["git", "-C", str(repo), "init", "-q"], ["git", "-C", str(repo), "config", "core.hooksPath", "/dev/null"], ["git", "-C", str(repo), "config", "user.email", "g@example.invalid"], ["git", "-C", str(repo), "config", "user.name", "g"]):
        subprocess.run(command, check = True, capture_output = True)

    (repo / "f.txt").write_text("x\n", encoding = "utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check = True, capture_output = True, encoding = "utf-8").stdout.strip()
    plain = tmp_path / "not-a-checkout"
    plain.mkdir()
    monkeypatch.chdir(repo)

    for value in (str(plain), "/nonexistent/typo", str(repo)):
        monkeypatch.setenv("CELESTIA_ARTIFACT_ROOT", value)
        root, problems = pr_gate_module._comment_gate_root(head, required = True)
        assert root == str(repo.resolve()), (value, root)
        assert problems == [], (value, problems)

def test_a_checkout_that_lacks_the_head_fetches_it_before_refusing(tmp_path, monkeypatch):
    """The normal state, not an operator error: a CI clone with a narrow refspec.

    Several repositories in this family set `remote.origin.fetch` to the trunk
    only, so `git fetch origin` never brings a pull-request branch. The merge
    gate's own clone is in exactly that state for any PR it did not create. The
    resolver therefore fetches the head itself — by BRANCH when the payload
    supplied `head.ref` (always allowed), and only then refuses.
    MUT: fetch-before-refuse -- skipping the _fetch_head step in _comment_gate_root reds this test, the resolver refuses instead of fetching.

    Built as two repositories over the filesystem so no network is involved.
    """

    def git(repo, *argv):
        return subprocess.run(["git", "-C", str(repo), *argv], check = True, capture_output = True, encoding = "utf-8")

    upstream = tmp_path / "upstream"
    upstream.mkdir()

    subprocess.run(["git", "init", "-q", "--bare", str(upstream)], check = True, capture_output = True)

    work = tmp_path / "work"
    work.mkdir()

    for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g"), ("checkout", "-q", "-b", "master")):
        git(work, *argv)

    # A trunk commit first, so the clone has something to check out.
    (work / "trunk.txt").write_text("t\n", encoding = "utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "trunk")
    git(work, "remote", "add", "origin", str(upstream))
    git(work, "push", "-q", "origin", "master")
    # Then the PR branch, whose head the clone will NOT have.
    git(work, "checkout", "-q", "-b", "feature/x")
    (work / "f.py").write_text("x = 1\n", encoding = "utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "feature")
    head = git(work, "rev-parse", "HEAD").stdout.strip()
    git(work, "push", "-q", "origin", "feature/x")

    # The clone the merge gate runs in: initialized EMPTY and given the narrow
    # refspec several repositories here use, so the PR branch is genuinely absent.
    clone = tmp_path / "clone"
    clone.mkdir()
    git(clone, "init", "-q")
    git(clone, "remote", "add", "origin", str(upstream))
    git(clone, "config", "remote.origin.fetch", "+refs/heads/master:refs/remotes/origin/master")
    git(clone, "fetch", "-q", "origin", "master")
    assert subprocess.run(["git", "-C", str(clone), "cat-file", "-e", f"{head}^{{commit}}"], capture_output = True).returncode != 0, "the fixture must start WITHOUT the head"
    monkeypatch.chdir(clone)
    root, problems = pr_gate_module._comment_gate_root(head, required = True, branch = "feature/x")
    assert problems == [], problems
    assert root is not None, "the resolver must fetch the head instead of refusing"

def test_a_missing_git_is_named_as_such_not_blamed_on_the_checkout(tmp_path, monkeypatch):
    """Round 8's S1: "git is not installed" must not read as "not a checkout".

    Folding the two into one boolean produced a refusal that blamed the
    repository, its refspec and a `git fetch` command for a machine where git
    cannot run at all — three false statements in one line.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
        subprocess.run(["git", "-C", str(repo), *argv], check = True, capture_output = True)

    (repo / "f.txt").write_text("x\n", encoding = "utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
    monkeypatch.chdir(repo)
    # Every `git` invocation now fails to start, the shape of "git not on PATH".
    monkeypatch.setenv("PATH", str(tmp_path / "no-such-bin"))
    root, problems = pr_gate_module._comment_gate_root("a" * 40, required = True, branch = "feature/x")
    assert root is None, root
    joined = " ".join(problems)
    assert ("git could not be run here" in joined) and ("not found on PATH" in joined), problems
    assert "does not contain" not in joined, problems
    assert "refspec" not in joined, problems

def test_a_checkout_with_no_remote_says_so(tmp_path, monkeypatch):
    """Round 8's S2: no `origin` means no fetch was attempted, and the message must not claim one failed."""
    repo = tmp_path / "repo"
    repo.mkdir()

    for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
        subprocess.run(["git", "-C", str(repo), *argv], check = True, capture_output = True)

    (repo / "f.txt").write_text("x\n", encoding = "utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
    monkeypatch.chdir(repo)
    root, problems = pr_gate_module._comment_gate_root("a" * 40, required = True, branch = "feature/x")
    assert root is None, root
    joined = " ".join(problems)
    assert "no `origin` remote" in joined, problems
    assert "refspec" not in joined, problems
    assert "does not bring a PR branch" not in joined, problems

def test_a_default_refspec_is_not_blamed_for_the_failure(tmp_path, monkeypatch):
    """A wildcard refspec already fetches every branch: the advice must not say otherwise."""
    assert pr_gate_module._refspec_brings_branches("+refs/heads/*:refs/remotes/origin/*")
    assert pr_gate_module._refspec_brings_branches("unset")
    assert not pr_gate_module._refspec_brings_branches("+refs/heads/master:refs/remotes/origin/master")

def test_the_fetch_command_is_pasteable():
    """`shlex.quote`, not `repr`: a branch name must survive being pasted into a shell."""
    command = pr_gate_module._fetch_command("a" * 40, "feature/x")
    assert command == "git fetch origin refs/heads/feature/x", command
    assert "'" not in command, command

def test_a_narrowed_refspec_gets_the_explicit_fetch_advice(tmp_path, monkeypatch):
    """The one cell the matrix did not pin: a narrowed refspec must SAY so.

    A unit test on `_refspec_brings_branches` is not enough — the LIVE message
    could still claim a plain `git fetch origin` would work. This drives the
    resolver against a real repository whose `remote.origin.fetch` is the
    narrowed form, with a head it does not have, and asserts the advice names
    the explicit refspec and would actually help.

    Includes the shapes that string searching got wrong: a wildcard
    DESTINATION, and a legitimately narrow `*-release` source.
    """

    def make(base, refspec):
        base.mkdir(parents = True, exist_ok = True)
        repo = base / "repo"
        repo.mkdir()

        for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
            subprocess.run(["git", "-C", str(repo), *argv], check = True, capture_output = True)

        (repo / "f.txt").write_text("x\n", encoding = "utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
        # An `origin` that cannot be reached, so the self-heal fetch fails fast.
        (base / "nowhere.git").mkdir()
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(base / "nowhere.git")], check = True, capture_output = True)
        subprocess.run(["git", "-C", str(repo), "config", "remote.origin.fetch", refspec], check = True, capture_output = True)

        return repo

    # Both are VALID refspecs that fetch exactly one branch. `refs/remotes/origin/*`
    # as a DESTINATION is rejected by git itself ("invalid refspec"), which breaks
    # every later git call in the repository — the shape to guard against is a
    # wildcard-looking destination that git DOES accept, like a shadow branch.
    for index, refspec in enumerate(("+refs/heads/master:refs/remotes/origin/master", "+refs/heads/master:refs/remotes/origin/master/x")):
        repo = make(tmp_path / f"case{index}", refspec)
        monkeypatch.chdir(repo)
        root, problems = pr_gate_module._comment_gate_root("a" * 40, required = True, branch = "feature/x")
        assert root is None, (refspec, root)
        joined = " ".join(problems)
        assert "does not bring a PR branch" in joined, (refspec, problems)
        assert "git fetch origin refs/heads/feature/x" in joined, (refspec, problems)
        assert "fetches all branches" not in joined, (refspec, problems)

def test_a_wildcard_refspec_is_not_blamed(tmp_path, monkeypatch):
    """The other side: a wildcard SOURCE already fetches every branch."""
    repo = tmp_path / "repo"
    repo.mkdir()

    for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
        subprocess.run(["git", "-C", str(repo), *argv], check = True, capture_output = True)

    (repo / "f.txt").write_text("x\n", encoding = "utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(tmp_path / "nowhere.git")], check = True, capture_output = True)
    monkeypatch.chdir(repo)
    root, problems = pr_gate_module._comment_gate_root("a" * 40, required = True, branch = "feature/x")
    assert root is None, root
    joined = " ".join(problems)
    assert "fetches all branches" in joined, problems
    assert "does not bring a PR branch" not in joined, problems

def test_a_narrow_release_pattern_is_not_a_wildcard():
    """`refs/heads/*-release` is a narrow source, not the full wildcard."""
    assert not pr_gate_module._refspec_brings_branches("+refs/heads/*-release:refs/remotes/origin/*-release")
    assert not pr_gate_module._refspec_brings_branches("+refs/heads/master:refs/remotes/origin/*")
    assert pr_gate_module._refspec_brings_branches("+refs/heads/*:refs/remotes/origin/*")

def test_every_fetch_refspec_is_read_not_only_the_last(tmp_path):
    """`--get` returns one value; the setting is multi-valued.

    A checkout can carry several `remote.origin.fetch` entries. Reading only the
    last one judges the checkout on whichever was written last — and a narrow
    entry followed by a wildcard one then reads as "fetches everything" when it
    does not. `--get-all` is what makes the judgement cover what git will
    actually fetch.
    MUT: get-all-refspecs -- changing _remote_refspec back to --get reds this test, the master entry is dropped out of the judgement.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    for argv in (("init", "-q"), ("config", "core.hooksPath", "/dev/null"), ("config", "user.email", "g@example.invalid"), ("config", "user.name", "g")):
        subprocess.run(["git", "-C", str(repo), *argv], check = True, capture_output = True)

    (repo / "f.txt").write_text("x\n", encoding = "utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(tmp_path / "nowhere.git")], check = True, capture_output = True)
    # `remote add` writes the default wildcard refspec itself; clear it so the
    # fixture is exactly the two narrow entries this case is about.
    subprocess.run(["git", "-C", str(repo), "config", "--unset-all", "remote.origin.fetch"], check = True, capture_output = True)
    # Two narrow entries: `--get` would return only the second.
    subprocess.run(["git", "-C", str(repo), "config", "--add", "remote.origin.fetch", "+refs/heads/master:refs/remotes/origin/master"], check = True, capture_output = True)
    subprocess.run(["git", "-C", str(repo), "config", "--add", "remote.origin.fetch", "+refs/heads/release:refs/remotes/origin/release"], check = True, capture_output = True)
    entries = pr_gate_module._remote_refspec(str(repo))
    assert ("master" in entries) and ("release" in entries), entries
    assert not pr_gate_module._refspec_brings_branches(entries), entries
    # Multiple refspecs fetch INDEPENDENTLY: one wildcard source covers every
    # branch, so the mixed shape DOES bring them all. Asserting the opposite
    # pinned a bug against git's own semantics (round 11).
    assert pr_gate_module._refspec_brings_branches("+refs/heads/master:refs/remotes/origin/master\n+refs/heads/*:refs/remotes/origin/*")

class test_comment_gate_plumbing:
    def test_claim_in_an_added_comment_refuses(self, capsys):
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH)
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        err = capsys.readouterr().err
        assert "comment-gate: packages/vue/src/useHighlight.test.ts:1" in err
        assert "MERGE REFUSED" in err

    def test_anchored_claim_passes(self, capsys):
        pr, diff = _comment_pr(COMMENT_ANCHORED_PATCH)
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0
        assert "gate passed" in capsys.readouterr().out

    def test_mutation_row_in_the_block_passes(self, capsys):
        pr, diff = _comment_pr(COMMENT_ROW_PATCH)
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0
        capsys.readouterr()

    def test_the_same_claim_in_production_code_is_out_of_scope(self, capsys):
        # Production comments are deliberately out of scope (see the scanner's
        # docstring): the gate judges test files only.
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH, filename = "packages/vue/src/useHighlight.ts")
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0
        assert "nothing to judge" in capsys.readouterr().out

    def test_unreadable_diff_refuses_blind(self, capsys):
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH)
        runner = diff_runner(pr, diff, diff_status = 500)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        assert "refusing blind" in capsys.readouterr().err

    def test_truncated_diff_refuses_instead_of_certifying_part(self, capsys):
        # GitHub cuts a big diff and appends a marker line. A gate that scanned
        # the visible part would report green over evidence it never saw.
        # MUT:truncated-diff — this case reds if the marker is ignored.
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH)
        truncated = "diff --git a/src/only.ts b/src/only.ts\n--- a/src/only.ts\n+++ b/src/only.ts\n@@ -1,0 +1,1 @@\n+// neutral\n[truncated 7 lines]"
        runner = diff_runner(pr, truncated)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        assert "truncated" in capsys.readouterr().err

    def test_empty_diff_refuses_blind(self, capsys):
        pr, _diff = _comment_pr(COMMENT_CLAIM_PATCH)
        runner = diff_runner(pr, "   \n")
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        assert "refusing blind" in capsys.readouterr().err

    def test_a_re_indented_comment_still_refuses_at_the_merge_chain(self, capsys):
        """Shape A is deliberately not in this PR (see the scanner's docstring).

        chest #3020 was waived for this shape, and the waiver is still needed
        after this change: the exemption cannot be drawn from the diff without
        also exempting a claim moved away from its anchor (review round 1 of
        #398 measured both directions). Pinned so the boundary is load-bearing
        rather than incidental.
        MUT:371-shape-a -- re-implementing the exemption here reds this test.
        """
        pr, diff = _comment_pr("@@ -1,1 +1,1 @@\n-// measured: the clamp does not run for the first sample\n+    // measured: the clamp does not run for the first sample\n", filename = "packages/vue/src/fmt.test.ts")
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        err = capsys.readouterr().err
        assert "comment-gate: packages/vue/src/fmt.test.ts:1" in err
        assert "MERGE REFUSED" in err

    def test_a_test_change_with_no_comment_skips_the_gate_loudly(self, capsys):
        # #371: a test file reformatted with no comment line of its own. The
        # skip is announced, and an agreeing re-count is what lets it pass.
        pr, diff = _comment_pr("@@ -1,0 +1,1 @@\n+expect(1).toBe(1);\n", filename = "packages/vue/src/bare.test.ts")
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0
        out = capsys.readouterr().out
        assert ("nothing to judge" in out) and ("independent re-count" in out)

    def test_a_quoted_test_path_reaches_the_comment_gate(self, capsys):
        """#398 round 2 M12: _diff_paths is what decides whether the comment gate runs.

        A git-quoted test path used to come back as no path at all, and this
        function's caller read that as "no test file in this PR" and skipped the
        whole gate. The pin lives HERE, not only in the scanner, because this is
        the seam where the skip is decided.
        MUT:398-pr-gate-quoted-path -- reverting _diff_paths to a bare-only pattern makes the gate skip and reds this test.
        """
        bs = chr(92)
        q = chr(34)
        name = bs + "346" + bs + "265" + bs + "213.test.ts"
        body = "@@ -1,0 +1,1 @@" + chr(10) + "+// measured: this pin catches the reload" + chr(10)
        quoted = "diff --git " + q + "a/packages/vue/src/" + name + q + " " + q + "b/packages/vue/src/" + name + q + chr(10) + "--- " + q + "a/packages/vue/src/" + name + q + chr(10) + "+++ " + q + "b/packages/vue/src/" + name + q + chr(10) + body
        pr, _diff = _comment_pr(body, filename = "packages/vue/src/plain.test.ts")
        runner = diff_runner(pr, quoted)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        out = capsys.readouterr()
        assert "no test-file changes" not in out.out
        assert "MERGE REFUSED" in out.err

    def test_a_pathless_section_never_puts_none_into_the_gate_paths(self):
        """#398 round 11 S1: a mode-only/binary section names no path; _diff_paths must not hand None to is_test_path.

        The enumerator yields a (None, None) placeholder for such a section, and
        is_test_path(None) raises. The merge chain and the CLI --base/--range
        lanes both call this.
        MUT:398-pr-gate-none -- dropping the None filter makes this assertion see None.
        """
        NL = chr(10)
        section = NL.join(["diff --git tests/test_x.py tests/test_x.py", "old mode 100644", "new mode 100755", ""])
        assert pr_gate_module._diff_paths(section) == []
        twice = section + NL.join(["diff --git tests/test_x.py tests/test_x.py", "--- tests/test_x.py", "+++ tests/test_x.py", "@@ -1,0 +1,1 @@", "+# measured: this catches it", ""])
        assert pr_gate_module._diff_paths(twice) == ["tests/test_x.py"]

    def test_a_rename_into_a_b_slash_path_reaches_the_comment_gate(self, capsys):
        """#398 round 4 S0, at the seam: _diff_paths decides whether the gate runs, so the rename pin must live here too.

        MUT:398-pr-gate-rename -- reading the path from the diff --git split alone makes the gate skip and reds this test.
        """
        bs_name = "tests/my b/clamp.ts"
        body = "@@ -1,0 +1,1 @@" + chr(10) + "+// measured: this pin catches the reload" + chr(10)
        diff = "diff --git a/tests/old name.test.ts b/" + bs_name + chr(10) + "--- a/tests/old name.test.ts" + chr(10) + "+++ b/" + bs_name + chr(10) + body
        pr, _diff = _comment_pr(body, filename = "packages/vue/src/plain.test.ts")
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        out = capsys.readouterr()
        assert "no test-file changes" not in out.out
        assert pr_gate_module._diff_paths(diff) == ["tests/my b/clamp.ts"]
        assert ("tests/my b/clamp.ts:1" in out.err) and ("MERGE REFUSED" in out.err)

    def test_the_scanner_refusals_reach_the_merge_chain(self, capsys):
        """Zero-hit / zero-scanned refusals must refuse the MERGE, not just the module.

        Round 3's mutation 2 deleted the `report.problems` forwarding and every
        plumbing test stayed green: the scanner refused a comment-only neutral
        diff while the gate printed "gate passed". This is that case at the
        gate's own level.
        """
        pr, diff = _comment_pr("@@ -1,0 +1,1 @@\n+// a neutral comment\n", filename = "packages/vue/src/neutral.test.ts")
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        err = capsys.readouterr().err
        assert "zero behaviour-claim hits" in err
        assert "MERGE REFUSED" in err

    def test_break_glass_flag_skips_the_gate(self, capsys):
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH)
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner, comment_gate = False) == 0
        capsys.readouterr()

class test_lockfile_gate:
    """The fourth gate: a same-day ``@celestia-island/*`` pickup must carry its pin.

    Background (L14394): chest had a same-day-pin check, but only behind a
    ``push: master`` workflow — on 2026-12-04 three commits piled onto a
    lockfile that was already known-red and the build engine died ~60 ticks.
    These cases pin the merge-chain contract: the contributions reach the
    ``gated`` list (so the signed ``--waiver`` file cannot reach them), the
    skip is LOUD in both directions, and the refusal carries the copy-pasteable
    fix.

    Every case below runs the REAL checkout resolver against a real git
    repository whose HEAD is the payload's head — no ``_comment_gate_root``
    monkeypatch. R2's S0 was exactly that stub: it made a gate that read the
    working tree look like a gate that read the PR.

    Mutations: `MUT:lockfile-gated` — dropping the ``gated.extend(...)`` call
    makes the negative case go green; `MUT:lockfile-head-snapshot` — reading
    the files from disk instead of ``git show <head>:`` makes the
    tree-differs-from-head case go green.
    """

    def _enter(self, monkeypatch, root: "Path") -> None:
        """Point the checkout resolver at the fixture, the way its own docstring says.

        `_comment_gate_root` probes `_WORKSPACE_ROOT/<repo-name>` and then the
        cwd; the cwd is moved into the fixture (git walks up to its toplevel),
        so the REAL resolver runs against a real repository (MUT:lockfile-root)
        — no monkeypatched root — and an unrelated checkout never stands in.
        """
        monkeypatch.setattr(pr_gate_module, "_WORKSPACE_ROOT", root.parent)
        monkeypatch.chdir(root)

    def _repo(self, tmp_path, monkeypatch, *, pinned: bool, workspace: str | None = None) -> "tuple[Path, str]":
        """A git repository whose committed HEAD carries the fixture files."""
        root = tmp_path / "checkout"
        root.mkdir()
        self._enter(monkeypatch, root)

        if workspace is None:
            workspace = 'minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - "@celestia-island/hikari@0.55.532"\n'
            workspace += '  - "@celestia-island/hikari@0.55.538"\n' if pinned else ""

        if workspace:
            (root / "pnpm-workspace.yaml").write_text(workspace, encoding = "utf-8")

        (root / "pnpm-lock.yaml").write_text("packages:\n\n  '@celestia-island/hikari@0.55.538':\n    resolution: {integrity: sha512-x}\n", encoding = "utf-8")

        return root, self._commit(root, "head")

    def _git(self, root: "Path", *args: str) -> None:
        subprocess.run(["git", "-C", str(root), *args], check = True, capture_output = True)

    def _commit(self, root: "Path", message: str) -> str:
        """Commit the tree and return the commit SHA (hooks isolated first)."""

        if not (root / ".git").exists():
            self._git(root, "init", "-q", "-b", "gate")
            # A global pre-commit hook refuses an unclassifiable path; the same
            # isolation every checkout fixture in this file uses.
            self._git(root, "config", "core.hooksPath", "/dev/null")
            self._git(root, "config", "user.email", "gate@example.invalid")
            self._git(root, "config", "user.name", "gate")

        self._git(root, "add", "-A")
        self._git(root, "commit", "-q", "--allow-empty", "-m", message)
        probe = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check = True, capture_output = True, text = True)

        return probe.stdout.strip()

    def _pretend_published_now(self, monkeypatch):
        monkeypatch.setattr(same_day_pins_module, "_fetch_json", lambda url: {"time": {"0.55.532": "2026-01-01T00:00:00.000Z", "0.55.538": "2099-01-01T00:00:00.000Z"}})

    def _payload(self, head: str, body = None):
        # `head.ref` is empty on purpose: a fetch by branch would reach for the
        # network, and the checkout already contains the commit
        default_body = GOOD_BODY + re.sub(r"head=[0-9a-f]+", f"head={head[:13]}", GOOD_RECORD)
        return {"state": "open", "draft": False, "mergeable": True, "title": GOOD_TITLE, "body": body if body is not None else default_body, "base": {"ref": "master"}, "head": {"sha": head, "ref": ""}}

    def _runner(self, head: str, body = None, *, files = None):
        return diff_runner(self._payload(head, body), "@@ -1,0 +1,1 @@\n+x\n", files = files or ["pnpm-lock.yaml"])

    def test_a_locked_pickup_passes(self, tmp_path, monkeypatch, capsys):
        _root, head = self._repo(tmp_path, monkeypatch, pinned = True)
        self._pretend_published_now(monkeypatch)
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head)) == 0
        out = capsys.readouterr().out
        assert ("lockfile-gate: 1 celestia entries" in out) and ("all pinned" in out)

    def test_an_unpinned_pickup_refuses_with_the_fix(self, tmp_path, monkeypatch, capsys):
        # MUT:lockfile-gated — deleting the lockfile gate's `gated.extend` call
        # makes this green (the PR body and title are otherwise clean).
        _root, head = self._repo(tmp_path, monkeypatch, pinned = False)
        self._pretend_published_now(monkeypatch)
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head)) == 1
        err = capsys.readouterr().err
        assert "lockfile-gate: same-day pickup without an exact pin — @celestia-island/hikari@0.55.538 [MISSING PIN]" in err
        assert 'add to minimumReleaseAgeExclude: - "@celestia-island/hikari@0.55.538"' in err
        assert "MERGE REFUSED" in err

    def test_the_head_snapshot_decides_not_the_working_tree(self, tmp_path, monkeypatch, capsys):
        """R2 S0: a checkout parked on an earlier commit must not answer for the head.

        The head rolls the lockfile to 0.55.538 with NO pin; the working tree is
        then put back to the pinned 0.55.532 shape — the state a checkout sits
        in while someone reviews an earlier commit — the disk side is the green
        one, which is why reading it would certify this head (MUT:lockfile-head-
        snapshot turns the pair red).

        MUT:lockfile-head-snapshot — replacing the ``git show <head>:`` reader
        with the disk makes THIS case and its mirror (`…_when_the_head_itself_is
        _pinned`) both FAIL: the pair is red-in-red, each one certifying that its
        own side (head / disk) is the deciding one. Neither ever goes green
        under that mutation; the pair going 2-failed is the signal.
        """
        root, head = self._repo(tmp_path, monkeypatch, pinned = False)
        self._pretend_published_now(monkeypatch)
        # The working tree (and HEAD) move back to the pinned file, so the disk
        # is the "good" side and the PR head is the "bad" one.
        (root / "pnpm-workspace.yaml").write_text('minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - "@celestia-island/hikari@0.55.532"\n  - "@celestia-island/hikari@0.55.538"\n', encoding = "utf-8")
        self._commit(root, "parked on an older pin")
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head)) == 1
        assert "@celestia-island/hikari@0.55.538" in capsys.readouterr().err

    def test_an_unpinned_head_passes_when_the_head_itself_is_pinned(self, tmp_path, monkeypatch, capsys):
        """The mirror image: the DISK is red, the head is clean → green."""
        root, _old = self._repo(tmp_path, monkeypatch, pinned = True)
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check = True, capture_output = True, text = True).stdout.strip()
        self._pretend_published_now(monkeypatch)
        (root / "pnpm-workspace.yaml").write_text('minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - "@celestia-island/hikari@0.55.532"\n', encoding = "utf-8")
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head)) == 0
        assert "all pinned" in capsys.readouterr().out

    def test_an_unreachable_registry_refuses_the_merge(self, tmp_path, monkeypatch, capsys):
        """Chest #2942 R2: the gate is the only net, so "could not ask" != "pinned".

        With the post-merge workflow deleted, this run is what decides whether a
        pickup may land. A registry that does not answer used to produce
        `ok: ... all pinned` / exit 0 — a green line over packages nobody
        judged. MUT:registry-failure turns this case green again.
        """
        _root, head = self._repo(tmp_path, monkeypatch, pinned = True)

        def boom(url: str) -> dict:
            raise OSError("registry unreachable")

        monkeypatch.setattr(same_day_pins_module, "_fetch_json", boom)
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head)) == 1
        out, err = capsys.readouterr()
        assert "all pinned" not in out
        assert "lockfile-gate: cannot certify pins — @celestia-island/hikari went unjudged" in err
        assert "MERGE REFUSED" in err

    def test_a_registry_that_answers_without_a_publish_time_refuses_the_merge(self, tmp_path, monkeypatch, capsys):
        """The other unjudged branch at the gate: a 200 whose `time` map lacks
        the resolved version. It used to WARN and skip, so a registry that
        answered but knew nothing still reached `ok:`. MUT:no-publish-time-skip
        turns this green again.
        """
        _root, head = self._repo(tmp_path, monkeypatch, pinned = True)

        def empty_time(url: str) -> dict:
            return {"time": {}}

        monkeypatch.setattr(same_day_pins_module, "_fetch_json", empty_time)
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head)) == 1
        out, err = capsys.readouterr()
        assert "all pinned" not in out
        assert "lockfile-gate: cannot certify pins — @celestia-island/hikari went unjudged" in err
        assert "registry unreachable or no publish time" in err
        assert "MERGE REFUSED" in err

    def test_a_pr_that_touches_no_lockfile_is_a_loud_skip(self, tmp_path, monkeypatch, capsys):
        # MUT:lockfile-file-list — without the file-list check this run judges a
        # tree the PR never touched, and an unrelated PR goes red for a pin
        # somebody else forgot.
        _root, head = self._repo(tmp_path, monkeypatch, pinned = False)
        self._pretend_published_now(monkeypatch)
        runner = self._runner(head, files = ["packages/webui/src/App.vue"])
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = runner) == 0
        assert "touches no pnpm-lock.yaml" in capsys.readouterr().out

    def test_a_head_without_the_release_age_gate_is_a_loud_skip(self, tmp_path, monkeypatch, capsys):
        # A head that commits no `pnpm-workspace.yaml` has nothing to violate:
        # the gate says so (MUT:lockfile-reach) instead of inventing a refusal.
        _root, head = self._repo(tmp_path, monkeypatch, pinned = True, workspace = "")
        self._pretend_published_now(monkeypatch)
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head)) == 0
        assert "no release-age gate" in capsys.readouterr().out

    def test_the_signed_waiver_never_covers_the_lockfile_gate(self, tmp_path, monkeypatch, capsys):
        """The family property, proven at the callee: `--waiver` cannot reach it.

        A c3=0 body makes the signed waiver file fire (it suppresses the record
        floor), so the run would be green — except that the missing pin is
        structural and the waiver's waivable set is exactly `c3 < 3`. MUT: if
        the lockfile refusals were folded into `problems` instead of `gated`,
        the waiver would swallow them and this case goes green.
        """
        _root, head = self._repo(tmp_path, monkeypatch, pinned = False)
        self._pretend_published_now(monkeypatch)
        alerts = tmp_path / "_alerts"
        alerts.mkdir()
        waiver = alerts / "pr-merge-waiver-r-1.md"
        waiver.write_text("pr: 1\nhead: " + head + "\nbasis: " + ("x" * 60) + "\nc3-not-fabricated: yes\nsigned: lead 2026-12-04\n", encoding = "utf-8")
        body = GOOD_BODY + "verify: rounds=1 clean=0 S0=0 S1=0 S2=0 S3=0 hardcap=no gates=5 head=aaaaaaaaaaaaa c3=0"
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head, body), waiver = waiver) == 1
        out, err = capsys.readouterr()
        assert "🔓 waiver" in out
        assert "lockfile-gate: same-day pickup without an exact pin" in err

    def test_the_pr_body_entry_is_the_only_exception(self, tmp_path, monkeypatch, capsys):
        # The one supported exception: `lockfile-gate-waiver:` in the PR body,
        # announced in the merge log (MUT:lockfile-waiver).
        _root, head = self._repo(tmp_path, monkeypatch, pinned = False)
        self._pretend_published_now(monkeypatch)
        body = GOOD_BODY + re.sub(r"head=[0-9a-f]+", f"head={head[:13]}", GOOD_RECORD) + "\nlockfile-gate-waiver: the pin lands in the follow-up commit that this merge unblocks, tracked in the build lane\n"
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head, body)) == 0
        assert "lockfile-gate-waiver (PR body)" in capsys.readouterr().out

    def test_a_short_body_entry_is_refused_not_ignored(self, capsys):
        head = "a" * 40
        body = GOOD_BODY + GOOD_RECORD + "\nlockfile-gate-waiver: ok\n"
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = diff_runner(self._payload(head, body), "")) == 1
        assert "below the" in capsys.readouterr().err

    def test_break_glass_flag_skips_the_gate(self, tmp_path, monkeypatch, capsys):
        _root, head = self._repo(tmp_path, monkeypatch, pinned = False)
        self._pretend_published_now(monkeypatch)
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = self._runner(head), lockfile_gate = False) == 0
        assert "SKIPPED by --no-lockfile-gate" in capsys.readouterr().out

    def test_a_head_object_outside_the_checkout_refuses_not_skips(self, tmp_path, monkeypatch):
        """R3 S3-a: `_head_blob`'s OWN read failure, not the resolver's.

        A path that exists on disk but is not in the (missing) commit makes git
        say "exists on disk, but not in <sha>" — a message the skip test must
        not mistake for "this head does not carry the file". The probe on the
        commit object makes the two answers distinct; MUT:head-object-probe —
        dropping `git cat-file -e` turns the missing object into an empty skip.
        """
        root, _head = self._repo(tmp_path, monkeypatch, pinned = True)

        with pytest.raises(OSError, match = "is not a commit this checkout has"):
            pr_gate_module._head_blob(str(root), "b" * 40, "pnpm-workspace.yaml", absent_is_empty = True)

        # ... while a real commit that never carried the file is still a quiet skip.
        assert pr_gate_module._head_blob(str(root), _head, "not-in-this-commit.yaml", absent_is_empty = True) == ""

    def test_a_head_the_checkout_does_not_contain_refuses(self, tmp_path, monkeypatch, capsys):
        # Fail closed: a checkout that cannot produce the head's files must not
        # fall back to the disk (that fallback WAS the S0).
        _root, head = self._repo(tmp_path, monkeypatch, pinned = True)
        self._pretend_published_now(monkeypatch)
        monkeypatch.setattr(pr_gate_module, "_fetch_head", lambda *a, **k: (False, "no network in this test"))
        missing = "b" * 40
        assert _gate("o/r", 1, missing, allow_cjk = False, do_merge = False, runner = self._runner(missing)) == 1
        assert "lockfile-gate" in capsys.readouterr().err

    def test_the_relabelled_refusal_names_the_lockfile_waiver(self, tmp_path, monkeypatch):
        """The refusal this gate relabels names its OWN gate's waiver entry.

        Only a lockfile-gate waiver releases a lockfile-gate refusal, so the
        named exit is takeable in THIS lane alone (round 21, S2). The
        relabelled text also stays paste-safe: no wrap of it under any lead
        mints an entry of either gate.

        MUT:lockfile-relabel-tail - reverting the tail swap (keeping the
        category relabel) reddens the phrase asserts below by name.
        MUT:lockfile-relabel-sweep - deleting the sweep or narrowing its
        width/lead ranges reddens the cases/blocked asserts below.
        """
        _root, _head = self._repo(tmp_path, monkeypatch, pinned = True)
        missing = "b" * 40
        problems = pr_gate_module.lockfile_pin_problems("o/r", 1, runner = self._runner(missing), head = missing)

        assert len(problems) == 1, problems
        relabelled = problems[0]
        assert relabelled.startswith("lockfile-gate: "), relabelled[:60]
        assert "the lockfile-gate waiver entry in the body" in relabelled, relabelled
        assert "the comment-gate waiver entry in the body" not in relabelled, relabelled

        NL = chr(10)
        leads = ("", "    ", chr(9), "- ", "> ")
        honest_comment = "comment-gate-waiver: the visual baseline was regenerated by the harness and no prose changed in it"
        honest_lockfile = "lockfile-gate-waiver: the registry outage made the pin unresolvable; retried clean after"

        def sweep(message):
            blocked = []
            cases = 0

            for width in range(10, len(message)):
                wrapped = NL.join(message[at:at + width] for at in range(0, len(message), width))

                for lead in leads:
                    cases += 1
                    bare_comment, _ = pr_gate_module.comment_waiver(lead + wrapped + NL)
                    bare_lockfile, _ = pr_gate_module.lockfile_waiver(lead + wrapped + NL)
                    comment_grant, comment_problems = pr_gate_module.comment_waiver("x" + NL + lead + wrapped + NL + honest_comment + NL)
                    lockfile_grant, lockfile_problems = pr_gate_module.lockfile_waiver("x" + NL + lead + wrapped + NL + honest_lockfile + NL)

                    if (bare_comment is not None) or (bare_lockfile is not None) or (comment_grant is None) or (lockfile_grant is None) or comment_problems or lockfile_problems:
                        blocked.append((width, lead))

            return cases, blocked

        cases, blocked = sweep(relabelled)
        assert blocked == [], blocked[:3]
        assert cases == ((len(relabelled) - 10) * len(leads)), (cases, len(relabelled))
        assert cases >= 500, cases

        # MUT:lockfile-relabel-detector -- the negative control: the same
        # sweep must catch a message that itself carries a pasteable waiver
        # entry at a line start. Without this a silently disabled detection
        # passes as paste-safe (the relabelled text has no colon token, so
        # blocked can never fill on it alone).
        bad = relabelled + NL + "lockfile-gate-waiver: the registry outage made the pin unresolvable"
        bad_cases, bad_blocked = sweep(bad)
        assert bad_cases == ((len(bad) - 10) * len(leads)), (bad_cases, len(bad))
        assert bad_blocked, "the sweep must flag a message that already carries a waiver entry"

class test_comment_gate_waiver:
    """`--waiver` must NOT reach the comment gate; the body entry must."""

    def _waiver(self, tmp_path):
        alerts = tmp_path / "_alerts"
        alerts.mkdir()
        path = alerts / "pr-merge-waiver-r-1.md"
        path.write_text("pr: 1\nhead: " + ("a" * 40) + "\n" "basis: " + ("x" * 60) + "\n" "c3-not-fabricated: yes\nsigned: lead 2026-11-22\n", encoding = "utf-8")
        return path

    def test_signed_waiver_does_not_excuse_a_comment_claim(self, tmp_path, capsys):
        """A CLEAN ``c3=3`` body, so the unanchored claim is the ONLY refusal.

        Round 3 wrote this test with a ``c3=1`` fixture, which fails the record's
        own ``rounds >= max(4, c3+1)`` rule — an independent refusal — so
        ``assert rc == 1`` passed for the wrong reason and both review rounds
        found the "mutation control" it advertised to be a no-op. ``GOOD_RECORD``
        is clean: if this run ever goes green, the signed waiver reached the
        comment gate.
        """
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH)
        runner = diff_runner(pr, diff)
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner, waiver = self._waiver(tmp_path))
        assert rc == 1
        out, err = capsys.readouterr()
        # The signed channel still runs, and suppresses nothing here.
        assert "nothing (waiver unused)" in out
        assert "comment-gate: packages/vue/src/useHighlight.test.ts:1" in err

    def test_split_waivable_never_waives_a_comment_gate_refusal(self, monkeypatch):
        """The exclusion lives in the CALLEE, so a caller refactor cannot open it.

        Rounds 3 and 4 each broke the single-layer version by editing the CALL
        SITE: widen `_WAIVABLE_C3_RE`, move the merge above the split, and the
        signed waiver suppressed an unanchored claim — with a green suite both
        times. This reproduces that attack and asserts the classifier refuses.
        """
        from celestia_devtools.vcs import pr_gate as module

        monkeypatch.setattr(module, "_WAIVABLE_C3_RE", re.compile(r"^(?:verify record c3=(?P<c3>\d+) < 3|comment-gate: )"))
        blocking, waivable = module.split_waivable(["comment-gate: a.test.ts:1: // claim", "verify record c3=0 < 3"])
        assert blocking == ["comment-gate: a.test.ts:1: // claim"]
        assert waivable == ["verify record c3=0 < 3"]

    def test_the_comment_gate_category_is_never_waivable(self):
        from celestia_devtools.vcs import pr_gate as module

        assert module.split_waivable([f"{module.COMMENT_GATE_CATEGORY}: x"])[1] == []

    def test_gate_keeps_the_comment_gate_list_out_of_the_split(self):
        from celestia_devtools.vcs import pr_gate as module

        payload = inspect.getsource(module._gate)
        assert "split_waivable(problems)" in payload
        assert "split_waivable(gated)" not in payload

    def test_body_entry_excuses_and_is_announced(self, capsys):
        body = GOOD_BODY + GOOD_RECORD + "\ncomment-gate-waiver: the probe ids live in the linked issue, not the file\n"
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH, body = body)
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0
        out = capsys.readouterr().out
        assert "comment-gate-waiver (PR body)" in out
        assert "suppressed 2 comment-gate refusal(s)" in out

    def test_body_entry_excuses_an_unprintable_test_change(self, capsys):
        """The round-18 binary guard names this waiver as the way out; the way out must be real.

        A test file that changed in a way the diff does not print (a regenerated
        baseline fixture, a -diff attribute) is refused because the gate cannot
        judge it. The refusal tells the author to waive it explicitly, so a PR
        body entry must actually release it - and the release must be printed,
        never silent.
        MUT:398-binary-waiver -- making the body grant not reach the binary refusal reds this test.
        """
        binary = "Binary files a/" + "packages/vue/src/useHighlight.test.ts" + " and b/" + "packages/vue/src/useHighlight.test.ts" + " differ\n"
        pr, diff = _comment_pr(binary, body = GOOD_BODY + GOOD_RECORD)
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        refused = capsys.readouterr()
        assert ("comment-gate waiver" in refused.err) and ("does not print" in refused.err)

        body = GOOD_BODY + GOOD_RECORD + "\ncomment-gate-waiver: the visual baseline PNG was regenerated by the harness; no prose in it changed\n"
        pr, diff = _comment_pr(binary, body = body)
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 0
        out = capsys.readouterr().out
        assert "comment-gate-waiver (PR body)" in out
        assert "suppressed 1 comment-gate refusal(s)" in out

    def test_no_paste_of_the_unprintable_refusal_can_shadow_a_real_entry(self):
        """The refusal is readable prose, and an author may paste it into the body.

        If a line of it parsed as a waiver entry, the paste would turn a real
        entry into "two entries" and hard-block the honest waiver. The message
        therefore names no waiver token at all, so no wrap of it parses.
        MUT:398-binary-waiver -- putting the colon back into the message reds this test.
        """
        NL = chr(10)
        binary = "Binary files a/packages/vue/src/useHighlight.test.ts and b/packages/vue/src/useHighlight.test.ts differ" + NL
        refusal = _comment_gate_refusal("diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts" + NL + binary)
        honest = "comment-gate-waiver: the visual baseline was regenerated by the harness and no prose changed in it"
        blocked = []
        cases = 0

        widths = list(range(10, len(refusal)))
        leads = ('', '    ', chr(9), '- ', '> ')
        assert leads == ('', '    ', chr(9), '- ', '> ')
        assert widths == list(range(10, len(refusal))), (len(widths), widths[0], widths[-1])

        for width in widths:
            wrapped = NL.join(refusal[at:at + width] for at in range(0, len(refusal), width))
            cases += 1

            for lead in leads:
                grant, problems = pr_gate_comment_waiver("x" + NL + lead + wrapped + NL + honest + NL)
                cases += 1

                if grant is None:
                    blocked.append((width, lead, problems))

        assert (blocked == []) and (cases >= 500), (blocked[:3], cases)

    def test_a_wrapped_paste_of_the_truncated_refusal_mints_no_entry(self):
        """The truncated-diff refusal names the same waiver; a paste of it must not

        become a second entry beside an honest one. The message therefore names
        the entry without its colon, so no wrap of it parses as an entry.
        """
        NL = chr(10)
        blocked = []
        cases = 0
        pr, diff = _comment_pr("", body = GOOD_BODY + GOOD_RECORD)
        # a diff ending in the API truncation marker is refused as truncated
        diff = _diff_for("[truncated by the API]" + NL)
        real = pr_gate_module.comment_gate_problems("o/r", 1, "a" * 40, runner = diff_runner(pr, diff))
        assert real and ("truncated" in real[0]), real
        # the refusal must keep naming its exit: cutting the clause is the S2 this pins
        assert real == ["comment-gate: GitHub truncated the PR diff for a large PR — refusing to certify a diff the API cut short; split the PR, or release it with the comment-gate waiver entry in the body"]
        refusal = real[0]
        honest = "comment-gate-waiver: the visual baseline was regenerated by the harness and no prose changed in it"

        widths = list(range(10, len(refusal)))
        leads = ('', '    ', chr(9), '- ', '> ')
        assert leads == ('', '    ', chr(9), '- ', '> ')
        assert widths == list(range(10, len(refusal))), (len(widths), widths[0], widths[-1])

        for width in widths:
            wrapped = NL.join(refusal[at:at + width] for at in range(0, len(refusal), width))
            cases += 1

            for lead in leads:
                grant, problems = pr_gate_comment_waiver("x" + NL + lead + wrapped + NL + honest + NL)
                cases += 1

                if grant is None:
                    blocked.append((width, lead, problems))

        assert (blocked == []) and (cases >= 500), (blocked[:3], cases)

    def test_a_wrapped_paste_of_the_advice_refusal_mints_no_entry(self, tmp_path):
        """The missing-head advice names the same waiver; a paste of it must not

        become a second entry beside an honest one. The advice is pinned verbatim
        (it names the entry by description), and its sweep is floor-guarded.
        """
        NL = chr(10)
        advice = pr_gate_module._advice(str(tmp_path), "a" * 40, "main")
        assert advice == ("This checkout has no `origin` remote, so nothing can be fetched; add one and re-run, or waive the gate explicitly with the comment-gate waiver entry in the body")

        honest = "comment-gate-waiver: the visual baseline was regenerated by the harness and no prose changed in it"
        blocked = []
        cases = 0

        widths = list(range(10, len(advice)))
        leads = ('', '    ', chr(9), '- ', '> ')
        assert leads == ('', '    ', chr(9), '- ', '> ')
        assert widths == list(range(10, len(advice))), (len(widths), widths[0], widths[-1])

        for width in widths:
            wrapped = NL.join(advice[at:at + width] for at in range(0, len(advice), width))
            cases += 1

            for lead in leads:
                grant, problems = pr_gate_comment_waiver("x" + NL + lead + wrapped + NL + honest + NL)
                cases += 1

                if grant is None:
                    blocked.append((width, lead, problems))

        assert (blocked == []) and (cases >= 500), (blocked[:3], cases)

    def test_the_advice_branches_carry_no_parseable_token(self, tmp_path):
        """All three missing-head advice branches, each pinned verbatim:

        full text equality. No branch names the entry with its colon,
        and no paste of any branch can parse as an entry.
        """
        NL = chr(10)
        plain = tmp_path / "plain"
        plain.mkdir()
        plainadv = pr_gate_module._advice(str(plain), "a" * 40, "main")
        assert plainadv == ("This checkout has no `origin` remote, so nothing can be fetched; add one and re-run, or waive the gate explicitly with the comment-gate waiver entry in the body")
        wild = tmp_path / "wild"
        wild.mkdir()
        subprocess.run(["git", "-C", str(wild), "-c", "core.hooksPath=", "init", "-q"], capture_output = True, check = True)
        subprocess.run(["git", "-C", str(wild), "remote", "add", "origin", "https://example.com/o/r.git"], capture_output = True, check = True)
        wildadv = pr_gate_module._advice(str(wild), "a" * 40, "main")
        assert wildadv == ("This checkout fetches all branches (`remote.origin.fetch=+refs/heads/*:refs/remotes/origin/*`), so `git fetch origin` should bring it — the fetch failed for another reason (network, credentials). Re-run it, or waive the gate explicitly with the comment-gate waiver entry in the body")
        narrow = tmp_path / "narrow"
        narrow.mkdir()
        subprocess.run(["git", "-C", str(narrow), "-c", "core.hooksPath=", "init", "-q"], capture_output = True, check = True)
        subprocess.run(["git", "-C", str(narrow), "remote", "add", "origin", "https://example.com/o/r.git"], capture_output = True, check = True)
        subprocess.run(["git", "-C", str(narrow), "config", "remote.origin.fetch", "+refs/heads/master:refs/remotes/origin/master"], capture_output = True, check = True)
        narrowadv = pr_gate_module._advice(str(narrow), "a" * 40, "main")
        assert narrowadv == ("This checkout's refspec is `+refs/heads/master:refs/remotes/origin/master`, so a plain `git fetch origin` does not bring a PR branch; run `git fetch origin refs/heads/main`, or waive the gate explicitly with the comment-gate waiver entry in the body")
        honest = "comment-gate-waiver: the visual baseline was regenerated by the harness and no prose changed in it"
        blocked = []
        cases = 0
        blocked_count = 0

        for text in (plainadv, wildadv, narrowadv):
            widths = list(range(10, len(text)))
            assert widths == list(range(10, len(text))), (len(widths), widths[0], widths[-1])

            for lead in ('', '    ', chr(9), '- ', '> '):
                for width in widths:
                    wrapped = NL.join(text[at:at + width] for at in range(0, len(text), width))
                    cases += 1
                    grant, _ = pr_gate_comment_waiver("x" + NL + lead + wrapped + NL + honest + NL)
                    cases += 1

                    if grant is None:
                        blocked.append((lead, width))
                        blocked_count += 1

        assert (blocked_count == 0) and (cases >= 1500), (blocked[:3], cases)

    def test_body_entry_does_not_excuse_a_bad_title(self, capsys):
        body = GOOD_BODY + GOOD_RECORD + "\ncomment-gate-waiver: the probe ids live in the linked issue, not the file\n"
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH, body = body, title = "probe-x (#2758)")
        runner = diff_runner(pr, diff)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner) == 1
        capsys.readouterr()

class test_comment_waiver_entry:
    """The body entry: one per PR, a real reason, prose only."""

    def test_absent_entry_is_legal(self):
        grant, problems = pr_gate_comment_waiver(GOOD_RECORD)
        assert grant is None
        assert problems == []

    def test_reason_is_read_verbatim(self):
        grant, problems = pr_gate_comment_waiver("comment-gate-waiver: the ids live in the linked issue")
        assert problems == []
        assert grant is not None
        assert grant.reason == "the ids live in the linked issue"

    def test_short_reason_refused(self):
        grant, problems = pr_gate_comment_waiver("comment-gate-waiver: ok")
        assert grant is None
        assert problems and ("floor" in problems[0])

    def test_two_entries_refused(self):
        text = "comment-gate-waiver: the ids live in the linked issue, page two\n" "comment-gate-waiver: and also in the archived probe log somewhere\n"
        grant, problems = pr_gate_comment_waiver(text)
        assert grant is None
        assert problems and ("2 comment-gate-waiver entries" in problems[0])

    def test_fenced_entry_is_not_a_grant(self):
        text = "```\ncomment-gate-waiver: <reason goes here, never a real grant>\n```\n"
        grant, problems = pr_gate_comment_waiver(text)
        assert grant is None
        assert problems == []

    def test_an_indented_entry_is_not_a_grant(self):
        """Round 5: a template copy-pasted into an indented block became a live grant.

        The verify record already refuses exactly this shape ("it reads as a
        template, not a record"); the waiver lane now agrees with it.
        """
        text = "verify: x\n\n    comment-gate-waiver: the ids live in the linked issue, page two\n"
        grant, problems = pr_gate_comment_waiver(text)
        assert grant is None
        assert problems and ("indented code block" in problems[0])

    def test_a_tab_led_entry_is_indented_too(self):
        """Round 6: a narrower regex let `"\t  entry"` through while the record refused it."""
        text = "\t  comment-gate-waiver: the ids live in the linked issue, page two\n"
        grant, problems = pr_gate_comment_waiver(text)
        assert grant is None
        assert problems and ("indented code block" in problems[0])

    def test_three_spaces_are_prose_no_four_are_a_block(self):
        # Parity with the verify record's own rule: lead of >=4 chars, or a tab.
        assert pr_gate_comment_waiver("   comment-gate-waiver: the ids live in the linked issue, page two")[0] is not None
        assert pr_gate_comment_waiver("    comment-gate-waiver: the ids live in the linked issue, page two")[0] is None

    def test_a_zero_width_reason_is_not_a_reason(self):
        # A floor a run of U+200B satisfies is a mute button (round 6).
        grant, problems = pr_gate_comment_waiver("comment-gate-waiver: " + ("\u200b" * 30))
        assert grant is None
        assert problems

    def test_an_entry_in_prose_and_indented_refuses(self):
        text = "comment-gate-waiver: the ids live in the linked issue, page two\n    comment-gate-waiver: a second copy in an indented block\n"
        grant, problems = pr_gate_comment_waiver(text)
        assert grant is None
        assert problems and ("indented code block" in problems[0])

    def test_unclosed_fence_refuses(self):
        text = "```\ncomment-gate-waiver: the ids live in the linked issue, page two\n"
        grant, problems = pr_gate_comment_waiver(text)
        assert grant is None
        assert problems and ("unclosed" in problems[0])

    def test_body_problems_reports_a_malformed_entry(self):
        # A malformed exception must surface at merge time, not as "the gate
        # still says no" with no explanation.
        problems = body_problems(GOOD_RECORD + "\ncomment-gate-waiver: ok\n")
        assert any("floor" in p for p in problems)

    def test_body_problems_accepts_a_good_entry(self):
        assert body_problems(GOOD_RECORD + "\ncomment-gate-waiver: the ids live in the linked issue\n") == []

class test_comment_gate_cli:
    def test_cli_flag_reaches_the_gate(self, monkeypatch, capsys):
        seen: dict = {}

        def fake_gate(repo, pr, expect_head, **kwargs):
            seen.update(kwargs)
            return 0

        monkeypatch.setattr(pr_gate_module, "_gate", fake_gate)
        rc = pr_gate_module.main(["check", "--repo", "o/r", "--pr", "1", "--expect-head", "a" * 40])
        assert rc == 0
        assert seen["comment_gate"] is True

    def test_cli_break_glass_flag(self, monkeypatch, capsys):
        seen: dict = {}

        def fake_gate(repo, pr, expect_head, **kwargs):
            seen.update(kwargs)
            return 0

        monkeypatch.setattr(pr_gate_module, "_gate", fake_gate)
        rc = pr_gate_module.main(["check", "--repo", "o/r", "--pr", "1", "--expect-head", "a" * 40, "--no-comment-gate"])
        assert rc == 0
        assert seen["comment_gate"] is False

# ── artifact gate (phase 4, second cut) ─────────────────────────────────────
#
# The WIT-vs-bindings comparison lives in `celestia_devtools.lint.artifact_drift`;
# what these tests pin is the PLUMBING and the reach:
#
#   * a PR that touches neither the WIT nor the wasm bindings is a LOUD SKIP,
#     with no comparison run at all;
#   * a PR that touches either root runs the comparison against the checkout,
#     and a drift refusal reaches the merge verdict;
#   * `--waiver` does NOT reach it (the refusals ride the same `gated` channel
#     the comment gate uses) — MUT:artifact-waiver-blocked; and the PR-body
#     `artifact-gate-waiver:` entry does;
#   * the two gates are independent: waiving one is not waiving the other.
ARTIFACT_WIT_PATH = "packages/wasm/qr/wit/qr.wit"

def _artifact_workspace(tmp_path, monkeypatch, *, artifact_version = "0.1.0", wit_version = "0.1.0"):
    """A miniature hikari checkout and the env var that points the gate at it."""
    from celestia_devtools.lint import artifact_drift

    wit_dir = tmp_path / "packages" / "wasm" / "qr" / "wit"
    wit_dir.mkdir(parents = True)
    wit = f"package celestia:hikari-qr@{wit_version};\n\ninterface types {{\n    record thing {{ size: u8, }}\n}}\n\nworld qr {{\n    use types.{{thing}};\n}}\n"
    (wit_dir / "qr.wit").write_text(wit, encoding = "utf-8")
    interfaces = tmp_path / "packages" / "vue" / "src" / "wasm" / "qr" / "interfaces"
    interfaces.mkdir(parents = True)
    (interfaces / "celestia-hikari-qr-types.d.ts").write_text(f"/** @module Interface celestia:hikari-qr/types@{artifact_version} **/\n", encoding = "utf-8")
    monkeypatch.setenv("CELESTIA_ARTIFACT_ROOT", str(tmp_path))
    assert artifact_drift is not None
    return tmp_path

def _artifact_pr(files, body: str | None = None, **overrides):
    """A PR payload whose file list is ``files`` (the diff is irrelevant here)."""
    pr = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": body if body is not None else GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}
    pr.update(overrides)
    # A neutral claim-free patch: these tests are about the ARTIFACT gate, so the
    # comment gate must have nothing to say (a claim here would refuse first).
    neutral = _diff_for("@@ -1,0 +1,3 @@\n+// MUT: neutral-fixture\n+// measured: the fixture claim the MUT line above anchors\n+expect(1).toBe(1);\n", filename = "packages/vue/src/useHighlight.test.ts")
    return pr, neutral, files

# The PR-body prose gate rides the SAME family: refusals in `gated` (never in
# the waiver split), its own body token, and a loud skip when the body
# states nothing. MUT:body-gate-not-in-gated proves the split: moving the
# refusals into `problems` makes the signed-waiver case pass, not refuse. These pin the plumbing; the scan itself is tested in
# `tests/test_body_gate.py`.
BODY_UNSOURCED = "The suite went from 12 failed to 0 over the cut.\n"
BODY_ANCHORED = "The suite went from 12 failed to 0 over the cut.\n`vite build` → rc=0\n"

class test_body_gate_plumbing:
    def _gate(self, body, *, runner = None, **kwargs):
        pr = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": body, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}
        # An ANCHORED test-comment claim, so the comment gate is satisfied and
        # the body gate is the only thing under test here.
        diff = _diff_for(COMMENT_ANCHORED_PATCH)
        return _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner or diff_runner(pr, diff), **kwargs)

    def test_an_unsourced_quantity_refuses_the_merge(self, capsys):
        rc = self._gate(GOOD_BODY + GOOD_RECORD + "\n" + BODY_UNSOURCED)
        assert rc == 1
        err = capsys.readouterr().err
        assert f"{pr_gate_module.BODY_GATE_CATEGORY}: body:" in err
        assert "MERGE REFUSED" in err

    def test_an_anchored_body_passes(self, capsys):
        assert self._gate(GOOD_BODY + GOOD_RECORD + "\n" + BODY_ANCHORED) == 0
        assert "gate passed" in capsys.readouterr().out

    def test_a_body_with_no_statement_is_a_loud_skip(self, capsys):
        assert self._gate("Add the thing.\n" + GOOD_RECORD) == 0
        assert f"{pr_gate_module.BODY_GATE_CATEGORY}: no quantity or behaviour statement" in capsys.readouterr().out

    def test_an_empty_body_refuses_even_with_a_clean_record(self, capsys):
        # A record with no prose around it is not a body: the record check
        # accepts it and the body gate refuses it.
        assert self._gate(GOOD_RECORD) == 1
        assert "zero prose lines in the body" in capsys.readouterr().err

    def test_the_signed_waiver_does_not_excuse_a_body_claim(self, tmp_path, capsys):
        alerts = tmp_path / "_alerts"
        alerts.mkdir()
        waiver = alerts / "pr-merge-waiver-r-1.md"
        waiver.write_text("pr: 1\nhead: " + ("a" * 40) + "\n" + "basis: " + ("x" * 60) + "\n" + "c3-not-fabricated: yes\nsigned: lead 2026-11-23\n", encoding = "utf-8")
        rc = self._gate(GOOD_BODY + GOOD_RECORD + "\n" + BODY_UNSOURCED, waiver = waiver)
        assert rc == 1
        out, err = capsys.readouterr()
        assert "nothing (waiver unused)" in out
        assert f"{pr_gate_module.BODY_GATE_CATEGORY}: body:" in err

    def test_the_body_entry_excuses_and_is_announced(self, capsys):
        body = GOOD_BODY + GOOD_RECORD + "\n" + BODY_UNSOURCED + "body-gate-waiver: the figures live in the linked run log, page two\n"
        rc = self._gate(body)
        assert rc == 0
        out = capsys.readouterr().out
        assert f"{pr_gate_module.BODY_GATE_CATEGORY}-waiver (PR body)" in out
        assert "suppressed 1 body-gate refusal(s)" in out

    def test_the_body_entry_needs_a_reason(self, capsys):
        body = GOOD_BODY + GOOD_RECORD + "\n" + BODY_UNSOURCED + "body-gate-waiver: ok\n"
        assert self._gate(body) == 1
        assert "below the 20-character floor" in capsys.readouterr().err

    def test_the_body_category_is_never_waivable(self):
        # The category clause is belt-and-braces (the generic `else` already
        # blocks it); what a caller can OBSERVE is the widened-regex attack, so
        # this case pins both halves: the plain classifier, and the classifier
        # with the regex widened to swallow the body-gate shape.
        assert pr_gate_module.split_waivable([f"{pr_gate_module.BODY_GATE_CATEGORY}: body:1 (quantity): x"])[1] == []
        doc = inspect.getsource(pr_gate_module.split_waivable)
        assert "BODY_GATE_CATEGORY" in doc

        original = pr_gate_module._WAIVABLE_C3_RE

        try:
            pr_gate_module._WAIVABLE_C3_RE = re.compile(r"^(?:verify record c3=(?P<c3>\d+) < 3|body-gate: )")
            blocking, waivable = pr_gate_module.split_waivable([f"{pr_gate_module.BODY_GATE_CATEGORY}: body:1 (quantity): x", "verify record c3=0 < 3"])
        finally:
            pr_gate_module._WAIVABLE_C3_RE = original

        # The body-gate refusal stays blocking; the c3 refusal is still the one
        # thing a widened regex legitimately classifies as waivable.
        assert blocking == [f"{pr_gate_module.BODY_GATE_CATEGORY}: body:1 (quantity): x"]
        assert waivable == ["verify record c3=0 < 3"]

    def test_a_refusal_carrying_the_category_stays_blocking_under_a_widened_regex(self, monkeypatch):
        # Same attack as the comment gate's: widen the regex, and the classifier
        # still refuses — the exclusion lives in the callee.
        monkeypatch.setattr(pr_gate_module, "_WAIVABLE_C3_RE", re.compile(r"^(?:verify record c3=(?P<c3>\d+) < 3|body-gate: )"))
        blocking, waivable = pr_gate_module.split_waivable(["body-gate: body:1 (quantity): x", "verify record c3=0 < 3"])
        assert blocking == ["body-gate: body:1 (quantity): x"]
        assert waivable == ["verify record c3=0 < 3"]

    def test_the_merge_lane_prints_every_directive(self, capsys):
        # MUT:directive-printed-merge — dropping the `result.directives` loop in
        # `body_gate_problems` made a `body-gate-ok:` exemption a silent pass
        # inside the very merge it guards; MUT:directive-printed-merge pins it.
        body = "It printed 120 passed. body-gate-ok: the raw log lives in the linked issue, page two"
        assert pr_gate_module.body_gate_problems(body) == []
        out = capsys.readouterr().out
        assert "🔓" in out
        assert "body-gate-ok (PR body:1)" in out
        assert "the raw log lives in the linked issue, page two" in out

    def test_break_glass_flag_skips_the_gate_loudly(self, capsys):
        assert self._gate(GOOD_BODY + GOOD_RECORD + "\n" + BODY_UNSOURCED, body_gate = False) == 0
        assert f"{pr_gate_module.BODY_GATE_CATEGORY}: SKIPPED by --no-body-gate" in capsys.readouterr().out

    def test_the_cli_declares_the_flag(self):
        with pytest.raises(SystemExit) as info:
            pr_gate_module.main(["check", "--help"])

        assert info.value.code == 0

class test_artifact_gate_plumbing:
    def test_a_pr_touching_neither_root_is_a_loud_skip(self, tmp_path, monkeypatch, capsys):
        _artifact_workspace(tmp_path, monkeypatch)
        pr, diff, files = _artifact_pr(["packages/vue/src/App.vue"])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files)) == 0
        out = capsys.readouterr().out
        assert "artifact-drift: no hikari-shaped WIT / wasm-binding change" in out
        # MUT:artifact-drift-skip-reach — the skip used to print "no WIT /
        # wasm-binding changes", which never reds whether or not it judged
        # anything; the limit sentence is what pins that it does not claim a
        # verdict outside its hikari-shaped reach (tairitsu #265 round-9 seam).
        assert "says nothing about WIT under any other layout" in out

    def test_a_matching_tree_passes(self, tmp_path, monkeypatch, capsys):
        _artifact_workspace(tmp_path, monkeypatch)
        pr, diff, files = _artifact_pr([ARTIFACT_WIT_PATH])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files)) == 0
        capsys.readouterr()

    def test_a_version_drift_refuses_the_merge(self, tmp_path, monkeypatch, capsys):
        """The #1485 shape, at the merge chain: WIT moved, bindings did not."""
        _artifact_workspace(tmp_path, monkeypatch, wit_version = "0.2.0")
        pr, diff, files = _artifact_pr([ARTIFACT_WIT_PATH])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files)) == 1
        err = capsys.readouterr().err
        assert "artifact-drift: qr: types: wit@0.2.0 artifact 0.1.0" in err
        assert "MERGE REFUSED" in err

    def test_a_bindings_only_change_also_triggers_the_gate(self, tmp_path, monkeypatch, capsys):
        # Regenerating without moving the WIT is still drift surface.
        _artifact_workspace(tmp_path, monkeypatch, wit_version = "0.2.0")
        pr, diff, files = _artifact_pr(["packages/vue/src/wasm/qr/interfaces/celestia-hikari-qr-types.d.ts"])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files)) == 1
        assert "artifact-drift:" in capsys.readouterr().err

    def test_the_break_glass_flag_skips_it(self, tmp_path, monkeypatch, capsys):
        _artifact_workspace(tmp_path, monkeypatch, wit_version = "0.2.0")
        pr, diff, files = _artifact_pr([ARTIFACT_WIT_PATH])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files), artifact_drift = False) == 0
        capsys.readouterr()

class test_artifact_gate_waiver:
    def _waiver(self, tmp_path):
        alerts = tmp_path / "_alerts"
        alerts.mkdir()
        path = alerts / "pr-merge-waiver-r-1.md"
        path.write_text("pr: 1\nhead: " + ("a" * 40) + "\n" "basis: " + ("x" * 60) + "\n" "c3-not-fabricated: yes\nsigned: lead 2026-11-22\n", encoding = "utf-8")
        return path

    def test_signed_waiver_does_not_excuse_a_drift(self, tmp_path, monkeypatch, capsys):
        _artifact_workspace(tmp_path, monkeypatch, wit_version = "0.2.0")
        pr, diff, files = _artifact_pr([ARTIFACT_WIT_PATH])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files), waiver = self._waiver(tmp_path))
        assert rc == 1
        assert "artifact-drift: qr:" in capsys.readouterr().err

    def test_body_entry_excuses_and_is_announced(self, tmp_path, monkeypatch, capsys):
        _artifact_workspace(tmp_path, monkeypatch, wit_version = "0.2.0")
        body = GOOD_BODY + GOOD_RECORD + "\nartifact-gate-waiver: the bindings ship from a separate release train\n"
        pr, diff, files = _artifact_pr([ARTIFACT_WIT_PATH], body = body)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files)) == 0
        out = capsys.readouterr().out
        assert "artifact-drift-waiver (PR body)" in out
        assert "suppressed 1 artifact-drift refusal(s)" in out

    def test_the_two_gate_waivers_are_independent(self, tmp_path, monkeypatch, capsys):
        """Waiving the artifact gate must not waive the comment gate."""
        _artifact_workspace(tmp_path, monkeypatch)
        body = GOOD_BODY + GOOD_RECORD + "\nartifact-gate-waiver: the bindings ship from a separate release train\n"
        pr, diff = _comment_pr(COMMENT_CLAIM_PATCH, body = body)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff)) == 1
        assert "comment-gate: packages/vue/src/useHighlight.test.ts:1" in capsys.readouterr().err

    def test_a_short_artifact_reason_is_refused(self):
        grant, problems = pr_gate_module.artifact_waiver("artifact-gate-waiver: ok")
        assert grant is None
        assert problems and ("floor" in problems[0])

    def test_a_malformed_artifact_entry_refuses_at_merge_time(self):
        problems = body_problems(GOOD_RECORD + "\nartifact-gate-waiver: ok\n")
        assert any("floor" in item for item in problems)

class test_artifact_gate_round2:
    """Defects the review of this PR found in the WIRING."""

    def test_a_bad_explicit_root_refuses_instead_of_falling_back(self, monkeypatch):
        """A typo'd CELESTIA_ARTIFACT_ROOT must not silently judge /mnt/codespace/hikari."""
        monkeypatch.setenv("CELESTIA_ARTIFACT_ROOT", "/nonexistent/typo")
        root, problems = pr_gate_module._artifact_root()
        assert root is None
        assert problems and ("refusing rather than judging a tree the caller did not name" in problems[0])

    def test_a_valid_explicit_root_wins_over_the_cwd(self, tmp_path, monkeypatch):
        _artifact_workspace(tmp_path, monkeypatch)
        root, problems = pr_gate_module._artifact_root()
        assert root == str(tmp_path)
        assert problems == []

    def test_the_break_glass_skip_is_announced(self, tmp_path, monkeypatch, capsys):
        """An unrecorded skip is a green line that certifies nothing."""
        _artifact_workspace(tmp_path, monkeypatch, wit_version = "0.2.0")
        pr, diff, files = _artifact_pr([ARTIFACT_WIT_PATH])
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff, files = files), artifact_drift = False) == 0
        assert "SKIPPED by --no-artifact-gate" in capsys.readouterr().out

    def test_an_unidentifiable_cwd_refuses_instead_of_judging_hikari(self, tmp_path, monkeypatch):
        """A repo whose cwd is not a hikari checkout must not be judged against one.

        Round 3 found the earlier fix covering only the EXPLICIT branch: with no
        env var, a cwd without packages/wasm silently resolved to
        /mnt/codespace/hikari — a different repository entirely.
        """
        monkeypatch.delenv("CELESTIA_ARTIFACT_ROOT", raising = False)
        monkeypatch.chdir(tmp_path)
        root, problems = pr_gate_module._artifact_root()
        assert root is None
        assert problems and ("refusing blind rather than judging a tree nobody named" in problems[0])

    def test_a_cwd_that_is_a_checkout_is_accepted(self, tmp_path, monkeypatch):
        """The accepted-cwd branch needs its own test, not just the refusal."""
        stub = tmp_path / "hikari-like"
        (stub / "packages" / "wasm" / "qr" / "wit").mkdir(parents = True)
        (stub / "packages" / "wasm" / "qr" / "wit" / "qr.wit").write_text("package celestia:hikari-qr@0.1.0;\ninterface types {}\nworld qr {}\n", encoding = "utf-8")
        interfaces = stub / "packages" / "vue" / "src" / "wasm" / "qr" / "interfaces"
        interfaces.mkdir(parents = True)
        (interfaces / "celestia-hikari-qr-types.d.ts").write_text("/** @module Interface celestia:hikari-qr/types@0.1.0 **/\n", encoding = "utf-8")
        monkeypatch.delenv("CELESTIA_ARTIFACT_ROOT", raising = False)
        monkeypatch.chdir(stub)
        root, problems = pr_gate_module._artifact_root()
        assert root == str(stub)
        assert problems == []

class test_verify_chain_join:
    """2026-12-08 裁决（verify 链闭合）：head= 是正文与账本证据的 join 键，
    c3 车道必填并与被合并树同源；ledger join 让 pilot 仓在合并时证明
    「这个 head 真有记录」。负例都是变异证据：删对应分支必红。"""

    def test_c3_lane_requires_head(self):
        body = GOOD_RECORD.replace(" head=aaaaaaaaaaaaa", "")
        problems = body_problems(body)
        assert any("missing fields ['head']" in p for p in problems), problems

    def test_structural_lane_head_optional(self):
        assert body_problems(STRUCTURAL_BODY) == []

    def test_head_bad_format_rejected(self):
        body = re.sub(r"head=[0-9a-f]+", "head=ZZZZ", GOOD_RECORD)
        problems = body_problems(body)
        assert any("not a hex SHA prefix" in p for p in problems), problems

    def test_head_too_short_rejected(self):
        body = re.sub(r"head=[0-9a-f]+", "head=abc", GOOD_RECORD)
        assert any("not a hex SHA prefix" in p for p in body_problems(body))

    def test_model_field_accepted(self):
        body = GOOD_RECORD + " model=zai-coding-cn/glm-5.3-flash"
        assert body_problems(body) == []

    def test_model_bad_format_rejected(self):
        body = GOOD_RECORD + " model=glm-5.3-flash"
        assert any("not provider/model" in p for p in body_problems(body))

    def test_record_fields_fence_guard_has_a_direct_negative(self, tmp_path):
        # MUT:M8 的直接负测（R2 S3-b）：_record_fields 的 fence/shape 防护
        # 删掉时会拿 fenced 记录喂交叉校验——这条测试把「防护在位」本身钉死：
        # fenced-only 正文 → {}（防护生效）；fenced + prose 同树 → 仍只读 prose。
        from celestia_devtools.vcs.pr_gate import _record_fields
        fenced_only = "~~~\n" + GOOD_RECORD + "\n~~~"
        assert _record_fields(fenced_only) == {}
        assert _record_fields("> " + GOOD_RECORD) == {}
        assert _record_fields("    " + GOOD_RECORD) == {}
        both = "prose record below\n" + GOOD_RECORD
        assert _record_fields(both).get("head") == "aaaaaaaaaaaaa"
        assert _record_fields("") == {}
        assert _record_fields(GOOD_RECORD + "\n" + GOOD_RECORD) == {}

    def test_empty_head_blocked_everywhere(self):
        # R1 S2：空 head 让前缀比对恒真（静默放行）+ 交叉校验自熄——两处都硬阻断
        import tempfile as _tf

        with _tf.TemporaryDirectory() as _td:
            problems, _ = ledger_join("celestia-island/noa", "", ledger_root = _td)

        assert problems and ("refused an empty head" in problems[0])
        pr = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": ""}, "base": {"ref": "master"}}
        found = check_pr(pr, expect_head = "a" * 40)
        assert any("nothing to join it to" in p for p in found), found

    def test_gate_wiring_pilot_blocks_without_record(self, tmp_path, monkeypatch, capsys):
        # R1 S1（旗舰意图的承重接线）：_gate 必须真的调用 ledger_join——
        # pilot 仓 + 无记录账本 → rc=1 且 stderr 点名；删掉 _gate 里那 4 行
        # 接线，本测试必红（此前删之全绿 = 幽灵接线）。
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"r"})
        (tmp_path / "ledger").mkdir()  # 根在、无文件 = 「没记录」不是「没账本」
        monkeypatch.setattr(pr_gate_module, "VERIFY_LEDGER_ROOT", tmp_path / "ledger")
        pr = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}
        runner = _FakeRunner([(200, pr)])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner)
        assert rc == 1
        captured = capsys.readouterr()
        assert "verify ledger carries no record" in (captured.err + captured.out)

    def test_gate_wiring_non_pilot_prints_advisory(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: set())
        monkeypatch.setattr(pr_gate_module, "VERIFY_LEDGER_ROOT", tmp_path / "ledger")
        pr = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "a" * 40}, "base": {"ref": "master"}}
        runner = _FakeRunner([(200, pr)])
        rc = _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = runner)
        assert rc == 0
        assert "advisory" in capsys.readouterr().out

    def test_head_rejects_65_hex_and_uppercase(self):
        # R1 S3：上界 64 与小写 hex 各自要有夹具（变异存活过一次的形状）
        body65 = re.sub(r"head=[0-9a-f]+", "head=" + ("a" * 65), GOOD_RECORD)
        assert any("not a hex SHA prefix" in p for p in body_problems(body65))
        body_up = re.sub(r"head=[0-9a-f]+", "head=" + ("A" * 13), GOOD_RECORD)
        assert any("not a hex SHA prefix" in p for p in body_problems(body_up))

    def test_pilot_file_fallbacks(self, tmp_path, monkeypatch):
        # 空文件 → 回落创始对（rows or 默认）；坏编码 → 同样回落（R1 S3）
        empty = tmp_path / "empty.txt"
        empty.write_text("", encoding = "utf-8")
        monkeypatch.setattr(pr_gate_module, "_PILOT_FILE", empty)
        assert pilot_repos() == {"noa", "celestia-devtools"}
        bad = tmp_path / "bad.txt"
        bad.write_bytes(b"\xff\xfe noa\n")
        monkeypatch.setattr(pr_gate_module, "_PILOT_FILE", bad)
        assert pilot_repos() == {"noa", "celestia-devtools"}

    def test_check_pr_cross_checks_body_head_against_payload_head(self):
        pr = {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": GOOD_BODY + GOOD_RECORD, "head": {"sha": "d" * 40}, "base": {"ref": "master"}}
        problems = check_pr(pr, expect_head = "d" * 40)
        assert any("describes a different tree" in p for p in problems), problems
        ok = dict(pr, body = GOOD_BODY + re.sub(r"head=[0-9a-f]+", "head=" + ("d" * 13), GOOD_RECORD))
        assert check_pr(ok, expect_head = "d" * 40) == []

    # ── ledger join ────────────────────────────────────────────────────────
    def _ledger(self, tmp_path, repo, head, owner = "celestia-island"):
        root = tmp_path / "ledger"
        root.mkdir(exist_ok = True)
        short = repo.rsplit("/", 1)[-1]
        rec = json.dumps({"schema": "verify.run/1", "kind": "full", "repo": repo, "head": head, "agent": "t", "commands": [{"argv": ["x"], "exit_code": 0}]})
        (root / f"{owner}__{short}.jsonl").write_text(rec + "\n", encoding = "utf-8")
        return root

    def test_pilot_repo_blocks_without_record(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = tmp_path / "ledger"
        root.mkdir()  # 账本根在、但没有这个仓的文件 = 「没记录」而非「没账本」
        problems, advisory = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root)
        assert problems and ("no record for head" in problems[0]) and not advisory

    def test_pilot_repo_passes_with_matching_record(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = self._ledger(tmp_path, "celestia-island/noa", "f" * 40)
        problems, advisory = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root)
        assert (problems == []) and (advisory == "")

    def test_pilot_prefix_match(self, tmp_path, monkeypatch):
        # 账本记录存全 SHA、join 用 MIN_HEAD_PREFIX 前缀比对
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = self._ledger(tmp_path, "celestia-island/noa", ("f" * 40) + "0000")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root)
        assert problems == []

    def test_pilot_lanes_coverage_required_and_missing_refused(self, tmp_path, monkeypatch):
        # 2026-12-17 user ruling B: a body that declares the closure triple
        # (lanes=) must have all three LANE reports in the ledger; "some record
        # for this head" does not prove closure any more.
        # MUT:ledger-lanes-coverage-required
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = tmp_path / "ledger"
        root.mkdir()
        rows = []

        for lane in ("adv", "mut", "seam"):
            rows.append(json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": lane, "commands": [{"argv": [], "exit": 0}]}))

        (root / "celestia-island__noa.jsonl").write_text("\n".join(rows) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
        assert problems == [], problems
        # Negative control: drop the mutation lane's report.
        (root / "celestia-island__noa.jsonl").write_text("\n".join(rows[:2]) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
        assert problems and "mut" in problems[0], problems

    def test_lanes_not_required_for_old_c3_records(self, tmp_path, monkeypatch):
        # A record with just a generic agent (no lane) still satisfies the join
        # when the body does not declare lanes= — old c3-lane PRs are never
        # blocked by this gate.
        # MUT:lanes-gate-scoped-to-declaration
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = self._ledger(tmp_path, "celestia-island/noa", "f" * 40)
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root)
        assert problems == []

    def test_non_pilot_is_advisory_never_blocking(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        problems, advisory = ledger_join("celestia-island/hikari", "f" * 40, ledger_root = tmp_path / "missing")
        assert (problems == []) and ("advisory" in advisory)

    def test_ledger_lane_matching_finds_the_team_names(self, tmp_path, monkeypatch):
        # The seat names the team actually uses put the lane LAST
        # (`rv408-adv`) or split it with _ / space (S2 + surviving mutation,
        # 2026-12-17: deleting the whole prefix branch left 326 tests green).
        # MUT:ledger-lane-name-matching
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = tmp_path / "ledger"
        root.mkdir()
        rows = [
            json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": "rv408-adv", "commands": [{"argv": [], "exit": 0}]}),
            json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": "mut_1864", "commands": [{"argv": [], "exit": 0}]}),
            json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": "seam: round 3", "commands": [{"argv": [], "exit": 0}]}),
        ]
        (root / "celestia-island__noa.jsonl").write_text("\n".join(rows) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
        assert problems == [], problems
        # One record = one seat: a single agent named after all three lanes
        # must not satisfy the triple (S2, R2 adv review 2026-12-17).
        (root / "celestia-island__noa.jsonl").write_text(json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": "adv-mut-seam", "commands": [{"argv": [], "exit": 0}]}) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
        assert problems and ("mut" in problems[0] or "seam" in problems[0]), problems
        # The HEAD filter is load-bearing: reports for a DIFFERENT commit must
        # not satisfy this one (deleting the filter left 330 tests green — S1,
        # heterogeneous mutation review 2026-12-18; a triple on head "b" would
        # otherwise vouch for head "a").
        # MUT:ledger-head-scoped-reports
        rows_other = [
            json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "b" * 40, "agent": lane, "commands": [{"argv": [], "exit": 0}]})
            for lane in ("adv", "mut", "seam")
        ]
        (root / "celestia-island__noa.jsonl").write_text(json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": "t", "commands": [{"argv": [], "exit": 0}]}) + "\n" + "\n".join(rows_other) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
        assert problems, problems
        # A record whose recorded run FAILED is not a green seat (S1, the
        # heterogeneous mutation review 2026-12-18: deleting the exit filter
        # left 331 tests green).
        # MUT:ledger-red-seat-not-counted
        for writer_shape in ("exit", "exit_code"):
            red_rows = [
                json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": lane, "commands": [{"argv": [], writer_shape: 1}]})
                for lane in ("adv", "mut", "seam")
            ]
            (root / "celestia-island__noa.jsonl").write_text("\n".join(red_rows) + "\n", encoding = "utf-8")
            problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
            assert problems, (writer_shape, problems)
        # POSITIVE controls: a GREEN `exit_code` seat and a GREEN multi-command
        # record must COUNT — the negative legs above only prove red seats are
        # rejected.  Without these, "reject every exit_code record" and "reject
        # every multi-command record" were both mutation-survivors; the first
        # would refuse every record verify_record run ever writes (that writer
        # emits commands[].exit_code — S1, same review).
        # MUT:ledger-green-seat-positive
        for green_shape in ("exit", "exit_code"):
            green_rows = [
                json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": lane, "commands": [{"argv": [], green_shape: 0}]})
                for lane in ("adv", "mut", "seam")
            ]
            (root / "celestia-island__noa.jsonl").write_text("\n".join(green_rows) + "\n", encoding = "utf-8")
            problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
            assert problems == [], (green_shape, problems)
        # A multi-command record whose commands ALL pass is a green seat.
        multi_rows = [
            json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": lane, "commands": [{"argv": ["a"], "exit": 0}, {"argv": ["b"], "exit_code": 0}]})
            for lane in ("adv", "mut", "seam")
        ]
        (root / "celestia-island__noa.jsonl").write_text("\n".join(multi_rows) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
        assert problems == [], problems
        # BOTH ORDERINGS of a mixed record: the test used to carry only
        # [0, 1], so "check only the LAST command" survived as a mutation
        # (S3, the heterogeneous adv review 2026-12-18 — [1, 0] would have
        # been read as green).
        for ordering in ([0, 1], [1, 0]):
            mixed_rows = [
                json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": lane, "commands": [{"argv": ["a"], "exit": ordering[0]}, {"argv": ["b"], "exit": ordering[1]}]})
                for lane in ("adv", "mut", "seam")
            ]
            (root / "celestia-island__noa.jsonl").write_text("\n".join(mixed_rows) + "\n", encoding = "utf-8")
            problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
            assert problems, (ordering, problems)
        # Negative control: a lane-less agent must NOT count.
        rows[0] = json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": "t", "commands": [{"argv": [], "exit": 0}]})
        (root / "celestia-island__noa.jsonl").write_text("\n".join(rows) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root, require_lanes = True)
        assert problems and "adv" in problems[0], problems

    def test_malformed_ledger_lines_never_crash_the_join(self, tmp_path, monkeypatch):
        # A JSON array / scalar line parses but has no .get; the join used to
        # crash with AttributeError before reaching the new lanes code (S2, R2
        # adv review 2026-12-17).
        # MUT:ledger-scalar-line-no-crash
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = tmp_path / "ledger"
        root.mkdir()
        (root / "celestia-island__noa.jsonl").write_text("[1,2]\n42\n" + json.dumps({"schema": "verify.run/1", "kind": "sampled", "repo": "celestia-island/noa", "head": "f" * 40, "agent": "adv", "commands": [{"argv": [], "exit": 0}]}) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root)
        assert problems == [], problems

    def test_declares_lanes_only_fires_for_a_complete_declaration(self):
        # Pure-predicate leg: `_lanes_complete` decides which spellings are a
        # closure declaration.  The _gate WIRING itself (the line that passes
        # `require_lanes = _lanes_complete(...)`) is pinned by
        # `test_merge_path::test_lanes_gate_demands_three_reports_only_for_a_complete_triple`
        # — a constant True / False there is caught by THAT test, not this one
        # (S2, heterogeneous mutation review 2026-12-18: this comment used to
        # claim the wiring was covered here).
        # MUT:lanes-complete-predicate
        assert pr_gate_module._lanes_complete("123") is True
        assert pr_gate_module._lanes_complete("adv|mut|seam") is True
        assert pr_gate_module._lanes_complete("mut") is False
        # EXACTLY one of each — the set comparison accepted duplicates
        # ("adv|mut|seam|adv" / "123|1"), and no test covered that leg
        # (S1, heterogeneous mutation review 2026-12-18).
        for duplicated in ("adv|mut|seam|adv", "123|1", "adv|adv|mut|seam", "123|123"):
            assert pr_gate_module._lanes_complete(duplicated) is False, duplicated
        # THREE-token wrong combos: those are the only shapes the SET leg
        # catches (the length guard already rejects 2- and 4-token values), and
        # nothing pinned them — replacing the set comparison with `True` left
        # 331 green (S1, the heterogeneous adv review 2026-12-18).
        # MUT:lanes-canonical-set-leg
        for wrong_triple in ("112", "adv|mut|mut", "1|1|2", "adv|adv|seam", "1|2|2"):
            assert pr_gate_module._lanes_complete(wrong_triple) is False, wrong_triple
        assert pr_gate_module._lanes_complete("") is False
        assert pr_gate_module._lanes_complete("adv,mut,seam") is False

    def test_pilot_missing_ledger_root_is_loud_not_silent(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        problems, advisory = ledger_join("celestia-island/noa", "f" * 40, ledger_root = tmp_path / "missing")
        assert problems and ("missing on this machine" in problems[0])

    def test_pilot_list_falls_back_when_file_unreadable(self, monkeypatch):
        # pathlib.Path 已在模块级导入；这里只断言不可读文件回落到创始对
        monkeypatch.setattr(pr_gate_module, "_PILOT_FILE", Path("/nonexistent/pilot.txt"))
        assert pilot_repos() == {"noa", "celestia-devtools"}

    def test_corrupt_ledger_line_is_skipped_not_fatal(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pr_gate_module, "pilot_repos", lambda: {"noa"})
        root = tmp_path / "ledger"
        root.mkdir()
        (root / "celestia-island__noa.jsonl").write_text("{not json}\n" + json.dumps({"head": "f" * 40}) + "\n", encoding = "utf-8")
        problems, _ = ledger_join("celestia-island/noa", "f" * 40, ledger_root = root)
        assert problems == []

# ── snapshot gate (fifth member, 2026-12-10 L14500) ─────────────────────────
#
# The incident: arona #644 changed `packages/webui/src/App.tsx` + `host.ts` and
# did not rebuild the committed `crates/arona-ui-assets/dist` the engine embeds,
# so master's console kept the old sign-out while every gate stayed green. The
# repository HAD `scripts/check_ui_assets_fresh.py`; it was author-run.
#
# What these cases pin:
#
#   * the rule itself (glob semantics live in `tests/test_derived_artifacts.py`,
#     one level down);
#   * the manifest is read at `base.sha` — MUT:snapshot-base-read: reading the
#     HEAD manifest instead turns the head-narrowed case green;
#   * the refusal reaches `gated` — MUT:snapshot-gated: dropping the
#     `gated.extend` makes every stale case green;
#   * `--waiver` cannot reach it (the signed file's waivable set stays
#     `c3 < 3`), and the PR-body `snapshot-gate-waiver:` entry is the one
#     exception, announced on stdout;
#   * `--no-snapshot-gate` skips LOUDLY (MUT:snapshot-break-glass).
SNAPSHOT_MANIFEST_TEXT = """# Committed build outputs and the sources they are built from.
[[artifact]]
name = "console"
sources = ["packages/webui/**", "packages/ui/**"]
exclude = ["**/*.test.ts", "**/__snapshots__/**"]
output = ["crates/arona-ui-assets/dist/**"]
"""

class snapshot_runner:
    """A gh stub answering the PR payload, its file list, and the base manifest.

    The file list is paginated like the real endpoint: a page of exactly 100
    files makes the gate ask for page 2, which is how the "paths from the
    second page are seen" case is exercised without a network.

    ``manifest_status`` defaults to 404 (a repository that has not opted in);
    ``manifest`` is the raw text the contents endpoint answers.
    """

    def __init__(self, pr, files, *, manifest = None, manifest_status = None, page_size = 100, compare = None):
        self.pr = pr
        self.files = list(files)
        self.manifest = manifest
        self.manifest_status = manifest_status if manifest_status is not None else (200 if manifest is not None else 404)
        self.page_size = page_size
        self.compare = compare if compare is not None else {"status": "identical", "behind_by": 0, "ahead_by": 0}
        self.calls: list[tuple] = []

    def __call__(self, cmd, **kwargs):
        argv = [str(part) for part in cmd]
        accepted = ""

        for index, part in enumerate(argv):
            if (part == "-H") and ((index + 1) < len(argv)):
                accepted = argv[index + 1]

        self.calls.append(tuple(argv))
        joined = " ".join(argv)

        class _P:
            returncode = 0
            stdout = ""
            stderr = ""

        probe = _P()

        if accepted and ("vnd.github.diff" in accepted):
            probe.stdout = "HTTP/2.0 200 OK\n\n" + NEUTRAL_DIFF
            return probe

        if "/files" in joined:
            page = 1
            # `(?<![a-z_])page=` so `per_page=100` does not read as page 100 —
            # the regex once did, and every page request then answered empty.
            # MUT:stub-page-param
            matched = re.search(r"(?<![a-z_])page=(\d+)", joined)

            if matched:
                page = int(matched.group(1))

            start = (page - 1) * self.page_size
            chunk = self.files[start : start + self.page_size]

            # The artifact and lockfile gates read the same endpoint, and every
            # page after the first is answered EMPTY: the pagination walk in
            # `_pr_file_list` is keyed on "fewer than 100 entries", so an empty
            # tail ends it. Without the empty tail a 100-path fixture makes
            # those two gates re-read page 1 forever.
            if (page > 1) and (len(self.files) <= self.page_size):
                chunk = []

            # A bare string is a plain file; a dict is the endpoint's own entry
            # (a rename carries `previous_filename` beside `filename`).
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps([entry if isinstance(entry, dict) else {"filename": entry} for entry in chunk])
            return probe

        if f"/contents/{pr_gate_module.SNAPSHOT_MANIFEST}" in joined:
            # The manifest lives at the BASE commit, so the stub answers it only
            # for `ref=<base sha>`; any other ref gets the 404 a head whose copy
            # was deleted or narrowed gives. MUT:stub-ref-blind — answering
            # whatever the ref makes a HEAD-side read look like the base read.
            if (self.manifest_status == 200) and (f"ref={BASE_SHA}" not in joined):
                probe.returncode = 1
                probe.stdout = "HTTP/2.0 404 Not Found\n\n" + json.dumps({"message": "Not Found"})
            elif self.manifest_status != 200:
                probe.returncode = 1
                probe.stdout = f"HTTP/2.0 {self.manifest_status} Not Found\n\n" + json.dumps({"message": "Not Found"})
            else:
                probe.stdout = "HTTP/2.0 200 OK\n\n" + self.manifest

            return probe

        if "/contents/" in joined:
            # Any OTHER file at a ref — the merge chain also reads the root
            # lockfiles. Answering those with this gate's manifest is how a stub
            # lies (it made the lock gate read a TOML manifest as a pnpm lock and
            # refuse); 404 is what a repository without them returns.
            probe.returncode = 1
            probe.stdout = "HTTP/2.0 404 Not Found\n\n" + json.dumps({"message": "Not Found"})

            return probe

        if "/compare/" in joined:
            # The merged-check gate compares master...<base>; default "identical"
            # means every snapshot test that does not opt in has no lag to judge
            # (MUT:merged-check-stub-default-identical).
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.compare)
            return probe

        if "/pulls/" in joined:
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.pr)
            return probe

        raise AssertionError(f"unexpected gh call: {argv}")

BASE_SHA = "b" * 40
HEAD_SHA = "a" * 40

def snapshot_payload(body = None, *, base_sha = BASE_SHA, head = HEAD_SHA):
    """A clean PR payload carrying the base SHA the gate reads the manifest at."""
    return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "body": body if body is not None else GOOD_BODY + GOOD_RECORD, "head": {"sha": head}, "base": {"ref": "master", "sha": base_sha}}

class test_snapshot_gate:
    """The fifth gate: a source change must carry the snapshot it rebuilds."""

    def _run(self, files, *, body = None, manifest = SNAPSHOT_MANIFEST_TEXT, manifest_status = None, **kwargs):
        runner = snapshot_runner(snapshot_payload(body), files, manifest = manifest, manifest_status = manifest_status)
        rc = _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner, **kwargs)
        return rc, runner

    def test_a_source_only_change_refuses_with_the_count(self, capsys):
        """The #644 shape: two webui sources, no dist. MUT:snapshot-gated."""
        rc, _runner = self._run(["packages/webui/src/App.tsx", "packages/webui/src/host.ts", "packages/webui/src/sessionLogout.test.ts"])
        assert rc == 1
        err = capsys.readouterr().err
        # The test file is excluded, so the count is 2, not 3 — the number the
        # refusal prints is the number of SOURCES that moved.
        assert 'snapshot-gate: artifact "console" has 2 changed source path(s) but no change under crates/arona-ui-assets/dist/** — rebuild the committed snapshot in this PR (or declare snapshot-gate-waiver: <reason>)' in err
        assert "MERGE REFUSED" in err

    def test_a_source_change_with_the_snapshot_passes(self, capsys):
        rc, _runner = self._run(["packages/webui/src/App.tsx", "crates/arona-ui-assets/dist/index.html", "crates/arona-ui-assets/dist/assets/index-abc.js"])
        assert rc == 0
        assert "snapshot-gate: 1 committed artifact(s) consistent" in capsys.readouterr().out

    def test_an_output_only_change_passes(self, capsys):
        rc, _runner = self._run(["crates/arona-ui-assets/dist/index.html"])
        assert rc == 0
        capsys.readouterr()

    def test_an_excluded_path_is_not_a_source_change(self, capsys):
        # A test file under `packages/ui/**` is pruned by `exclude`; nothing else
        # moved, so the snapshot is not stale.
        rc, _runner = self._run(["packages/ui/src/host/index.test.ts", "packages/webui/src/__snapshots__/chrome.snap"])
        assert rc == 0
        out = capsys.readouterr().out
        # Nothing related: the green line says so instead of certifying the
        # entry anyway. MUT:judged-counts-all — counting the whole manifest
        # brings the "consistent" line back on a PR that touched none.
        assert "no declared artifact relates to the 2 changed path(s)" in out
        assert "committed artifact(s) consistent" not in out

    def test_a_rename_out_of_the_sources_refuses(self, capsys):
        """A source moved OUT of the globs is still a source change.

        GitHub lists a rename as the NEW name plus `previous_filename`; a file
        list that kept only the new name would show nothing under the console
        and let the artifact go stale silently. MUT:rename-origin-dropped —
        reading only `filename` turns this case green.
        """
        runner = snapshot_runner(snapshot_payload(None), [], manifest = SNAPSHOT_MANIFEST_TEXT)
        runner.files = [{"filename": "docs/App.tsx", "previous_filename": "packages/webui/src/App.tsx", "status": "renamed"}]
        rc = _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner)
        assert rc == 1
        assert 'artifact "console" has 1 changed source path(s)' in capsys.readouterr().err

    def test_a_rename_the_api_calls_changed_still_refuses(self, capsys):
        """`changed` is the pull-files endpoint's own bucket, and it moves the origin too.

        GitHub reports a rename it could not classify (a truncated diff, a mode
        change) as `status: "changed"`; the entry still carries
        `previous_filename`. Keeping the origin only for `renamed` would let a
        source moved out of the globs present as a docs change — the #644
        direction this gate exists to close. MUT:rename-origin-dropped (the
        status list narrowed to `renamed` alone) reds this.
        """
        runner = snapshot_runner(snapshot_payload(None), [], manifest = SNAPSHOT_MANIFEST_TEXT)
        runner.files = [{"filename": "docs/App.tsx", "previous_filename": "packages/webui/src/App.tsx", "status": "changed"}]
        rc = _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner)
        assert rc == 1
        assert 'artifact "console" has 1 changed source path(s)' in capsys.readouterr().err

    def test_an_entry_whose_two_names_are_equal_is_one_path(self, capsys):
        """A `previous_filename` equal to `filename` is no move — count it once.

        Without the dedupe the same path is listed twice and the refusal's
        count doubles. MUT:rename-origin-dropped (the `previous != filename`
        guard dropped) reds this: `has 2 changed source path(s)`.
        """
        runner = snapshot_runner(snapshot_payload(None), [], manifest = SNAPSHOT_MANIFEST_TEXT)
        runner.files = [{"filename": "packages/webui/src/App.tsx", "previous_filename": "packages/webui/src/App.tsx", "status": "renamed"}]
        rc = _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner)
        assert rc == 1
        assert 'has 1 changed source path(s)' in capsys.readouterr().err

    def test_a_copied_entrys_origin_is_not_a_source_change(self, capsys):
        """A COPY leaves its origin where it was: no source changed.

        GitHub lists a copy with `previous_filename` too; only a RENAME moves
        the origin out of the tree. MUT:copy-origin-counted — keeping the
        previous name for every status reds this.
        """
        runner = snapshot_runner(snapshot_payload(None), [], manifest = SNAPSHOT_MANIFEST_TEXT)
        runner.files = [{"filename": "docs/App.tsx", "previous_filename": "packages/webui/src/App.tsx", "status": "copied"}]
        rc = _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner)
        assert rc == 0
        out = capsys.readouterr().out
        assert "no declared artifact relates to the 1 changed path(s)" in out

    def test_a_rename_into_the_sources_refuses(self, capsys):
        # The other direction: a file arriving under `sources` counts too —
        # the artifact predates it, so it needs a rebuild. (The mirrored case;
        # MUT:rename-origin-dropped above covers the direction the old names
        # exist for, and this one passes either way, which is why it is a
        # regression guard rather than a pin.)
        runner = snapshot_runner(snapshot_payload(None), [], manifest = SNAPSHOT_MANIFEST_TEXT)
        runner.files = [{"filename": "packages/webui/src/App.tsx", "previous_filename": "docs/App.tsx", "status": "renamed"}]
        rc = _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner)
        assert rc == 1
        assert 'artifact "console" has 1 changed source path(s)' in capsys.readouterr().err

    def test_two_artifacts_only_the_stale_one_refuses(self, capsys):
        manifest = SNAPSHOT_MANIFEST_TEXT + """
[[artifact]]
name = "docs-bundle"
sources = ["docs/**"]
output = ["static/docs/**"]
"""
        rc, _runner = self._run(["packages/webui/src/App.tsx", "crates/arona-ui-assets/dist/index.html", "docs/en/guide.md"], manifest = manifest)
        assert rc == 1
        err = capsys.readouterr().err
        assert 'artifact "docs-bundle"' in err
        assert 'artifact "console"' not in err

    def test_two_stale_artifacts_are_both_named(self, capsys):
        # MUT:snapshot-second-refusal — swallowing every refusal after the
        # first loses a line a rebuild needs; both artifacts are named.
        manifest = SNAPSHOT_MANIFEST_TEXT + """
[[artifact]]
name = "docs-bundle"
sources = ["docs/**"]
output = ["static/docs/**"]
"""
        rc, _runner = self._run(["packages/webui/src/App.tsx", "docs/en/guide.md"], manifest = manifest)
        assert rc == 1
        err = capsys.readouterr().err
        assert ('artifact "console"' in err) and ('artifact "docs-bundle"' in err)

    def test_paths_from_a_second_page_are_seen(self, capsys):
        # 100 filler paths make the first page full; the source change sits on
        # page 2. MUT:snapshot-file-list — a single-page read goes green here.
        # The filler stays OUTSIDE the console's globs: a page of `dist/**`
        # paths would make the output side changed and mask the stale source.
        filler = [f"docs/en/filler-{index}.md" for index in range(100)]
        rc, runner = self._run([*filler, "packages/webui/src/App.tsx"])
        assert rc == 1
        assert any("page=2" in " ".join(call) for call in runner.calls), "the gate must read the second page"
        assert 'artifact "console"' in capsys.readouterr().err

    def test_the_manifest_is_read_at_the_base_commit(self, capsys):
        """MUT:snapshot-base-read — the contents request must carry `ref=<base sha>`."""
        _rc, runner = self._run(["crates/arona-ui-assets/dist/index.html"])
        contents = [call for call in runner.calls if "/contents/" in " ".join(call)]
        assert contents, "the gate must ask GitHub for the manifest"
        assert f"repos/o/r/contents/derived-artifacts.toml?ref={BASE_SHA}" in " ".join(contents[0])
        capsys.readouterr()

    def test_a_missing_manifest_is_an_inert_loud_skip(self, capsys):
        rc, _runner = self._run(["packages/webui/src/App.tsx"], manifest = None, manifest_status = 404)
        assert rc == 0
        captured = capsys.readouterr()
        assert "no derived-artifacts.toml at the base of #1 — nothing to judge" in captured.out
        assert "snapshot-gate" not in captured.err

    def test_a_pr_that_deletes_the_manifest_is_still_judged(self, capsys):
        """The base copy is what judges a PR that removes or narrows it.

        MUT:snapshot-base-read — with a HEAD-side read the manifest is gone
        (deleted) or narrowed by this very PR, and the case goes green.
        """
        rc, _runner = self._run(["derived-artifacts.toml", "packages/webui/src/App.tsx"])
        assert rc == 1
        err = capsys.readouterr().err
        assert 'artifact "console" has 1 changed source path(s)' in err

    def test_a_pr_editing_the_manifest_says_the_new_one_applies_next_merge(self, capsys):
        rc, _runner = self._run(["derived-artifacts.toml", "packages/webui/src/App.tsx", "crates/arona-ui-assets/dist/index.html"])
        assert rc == 0
        assert "applies from that merge on, not to itself" in capsys.readouterr().out

    @pytest.mark.parametrize("status", [204, 301, 302, 308, 401, 403, 429, 500, 502, 503])
    def test_an_unreadable_manifest_refuses_blind(self, status, capsys):
        """Every status but 404 refuses: auth, rate limit, the server's own errors.

        MUT:snapshot-status-pin — widening the skip to any one of these
        statuses in the gate reds its row (a 403 is the shape a rate-limited
        or under-permissioned token answers with on the real merge path; a 2xx
        or 3xx that is not 200 is no manifest either).
        """
        rc, _runner = self._run(["packages/webui/src/App.tsx"], manifest = None, manifest_status = status)
        assert rc == 1
        assert "cannot read derived-artifacts.toml at the base of #1" in capsys.readouterr().err

    def test_an_invalid_manifest_refuses_with_the_gate_category(self, capsys):
        rc, _runner = self._run(["packages/webui/src/App.tsx"], manifest = '[[artifact]]\nname = "console"\nsources = ["packages/webui/**"]\n')
        assert rc == 1
        assert "snapshot-gate: derived-artifacts.toml" in capsys.readouterr().err

    def test_the_signed_waiver_never_covers_the_snapshot_gate(self, tmp_path, capsys):
        """Both layers together: `--waiver` cannot reach a stale snapshot.

        A c3=0 body makes the signed file fire (it suppresses the record floor),
        so the run would be green — except the stale snapshot is structural.
        Layers keep it so, each redundant while another stands: this block runs
        AFTER the waiver split and routes its refusals into `gated`, the
        callee's category clause holds them out of any later split
        (`split_waivable`'s docstring), and the waivable regex matches the c3
        floor line only. With one layer removed — the refusals rerouted into
        `problems`, or the clause dropped — the refusal still stands (review
        ran both): that is the depth, so this is a property test, not a
        revert drill (the callee layer's drill is the pair in the next test).
        """
        alerts = tmp_path / "_alerts"
        alerts.mkdir()
        waiver = alerts / "pr-merge-waiver-r-1.md"
        waiver.write_text("pr: 1\nhead: " + HEAD_SHA + "\nbasis: " + ("x" * 60) + "\nc3-not-fabricated: yes\nsigned: lead 2026-12-10\n", encoding = "utf-8")
        body = GOOD_BODY + "verify: rounds=1 clean=0 S0=0 S1=0 S2=0 S3=0 hardcap=no gates=5 head=aaaaaaaaaaaaa c3=0"
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = body, waiver = waiver)
        assert rc == 1
        captured = capsys.readouterr()
        assert "🔓 waiver" in captured.out
        assert 'artifact "console" has 1 changed source path(s)' in captured.err

    def test_the_body_entry_is_the_only_exception(self, capsys):
        body = GOOD_BODY + GOOD_RECORD + "\nsnapshot-gate-waiver: the rebuild lands in the follow-up commit this merge unblocks\n"
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = body)
        assert rc == 0
        captured = capsys.readouterr()
        assert "snapshot-gate-waiver (PR body)" in captured.out
        assert "suppressed 1 snapshot-gate refusal(s)" in captured.out
        assert "the signed --waiver file never covers this gate" in captured.out

    def test_a_quoted_refusal_line_is_not_a_waiver(self, capsys):
        """A body that quotes the gate's own refusal is not a waiver.

        The refusal line carries the bare token and a colon; the waiver entry
        is the whole `snapshot-gate-waiver` token (the family matcher, as for
        the four sibling gates). Two layers keep a quote inert: `_gate_waiver`
        skips any line without the token at all, and the matcher needs the
        whole token — so the drill that reds this widens BOTH
        (MUT:snapshot-entry-bare-token), and widening the matcher alone is
        green because the line never reaches it.
        """
        quote = 'snapshot-gate: artifact "console" has 1 changed source path(s) but no change under crates/arona-ui-assets/dist/**'
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = GOOD_BODY + GOOD_RECORD + "\n> " + quote + "\n")
        assert rc == 1
        captured = capsys.readouterr()
        assert "snapshot-gate-waiver (PR body)" not in captured.out
        assert 'artifact "console" has 1 changed' in captured.err

    def test_the_body_entry_cannot_excuse_an_invalid_manifest(self, capsys):
        """A malformed glob is structural, whatever its line looks like.

        The library renders a glob problem as `artifact "console": sources glob
        …` — the same lead a stale refusal carries — so classifying by the
        rendered text read it as stale and let the body entry absorb it: a
        broken manifest merged green. The discriminator is the library's verdict
        (EXIT_USAGE), not the wording.
        MUT:verdict-by-exit — splitting on the rendered prefix reds this.
        """
        broken = SNAPSHOT_MANIFEST_TEXT.replace("sources = [\"packages/webui/**\"", "sources = [\"packages/webui/[x\"")
        assert broken != SNAPSHOT_MANIFEST_TEXT, "the fixture must actually be broken"
        body = GOOD_BODY + GOOD_RECORD + "\nsnapshot-gate-waiver: the rebuild lands in the very next commit after this merge, tracked in #999\n"
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = body, manifest = broken)
        assert rc == 1
        captured = capsys.readouterr()
        assert ("unclosed '['" in captured.err) or ("glob" in captured.err)
        assert "suppressed" not in captured.out

    def test_the_body_entry_cannot_excuse_an_unreadable_manifest(self, capsys):
        """MUT:waiver-reaches-blind — a waiver excuses a stale artifact only.

        The one fail-closed branch stays fail-closed; the drill is
        MUT:waiver-reaches-blind — routing every refusal through the grant.
        """
        body = GOOD_BODY + GOOD_RECORD + "\nsnapshot-gate-waiver: the engine embeds a pinned bundle for now, rebuilt next sprint\n"
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = body, manifest = None, manifest_status = 403)
        assert rc == 1
        captured = capsys.readouterr()
        assert "cannot read derived-artifacts.toml at the base of #1" in captured.err
        assert "suppressed" not in captured.out

    def test_a_hyphen_joined_flag_and_entry_is_not_a_waiver(self, capsys):
        """``--no-snapshot-gate snapshot-gate-waiver: <reason>`` on one line is no waiver.

        The flag's own text runs straight into the entry with a space between:
        a matcher looking for the token "as a whole word" anywhere in the line
        binds it (the hyphen before the token counts as a word boundary — a
        first cut of this gate shipped exactly that matcher, and review pulled
        it). The family matcher anchors the entry at the line's start, past
        decoration only, which is why this gate uses it unchanged.
        MUT:snapshot-entry-word-boundary — matching the token at any word
        boundary instead reds this.
        """
        line = "the merge uses --no-snapshot-gate snapshot-gate-waiver: " + ("x" * 40)
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = GOOD_BODY + GOOD_RECORD + "\n" + line + "\n")
        assert rc == 1
        captured = capsys.readouterr()
        assert "snapshot-gate-waiver (PR body)" not in captured.out
        assert 'artifact "console" has 1 changed' in captured.err

    def test_a_short_body_entry_is_refused_not_ignored(self, capsys):
        body = GOOD_BODY + GOOD_RECORD + "\nsnapshot-gate-waiver: ok\n"
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = body)
        assert rc == 1
        err = capsys.readouterr().err
        assert "below the" in err

    def test_break_glass_flag_skips_loudly(self, capsys):
        # MUT:snapshot-break-glass — the skip must leave a trace; a silent skip
        # is a green line that certifies nothing.
        rc, _runner = self._run(["packages/webui/src/App.tsx"], snapshot_gate = False)
        assert rc == 0
        assert "SKIPPED by --no-snapshot-gate" in capsys.readouterr().out

    def test_break_glass_flag_reports_an_unused_waiver(self, capsys):
        body = GOOD_BODY + GOOD_RECORD + "\nsnapshot-gate-waiver: the rebuild lands in the follow-up commit this merge unblocks\n"
        rc, _runner = self._run(["packages/webui/src/App.tsx"], body = body, snapshot_gate = False)
        assert rc == 0
        out = capsys.readouterr().out
        assert "snapshot-gate-waiver declared but the gate was skipped (--no-snapshot-gate)" in out
        assert "SKIPPED by --no-snapshot-gate" not in out

    def test_the_snapshot_category_is_never_waivable(self):
        """The callee layer: the category lands in `blocking`, like the body gate's twin.

        Belt-and-braces by design (see `split_waivable`'s docstring): with the
        regex unwidened the generic branch blocks the line anyway, so dropping
        the clause ALONE is invisible. MUT:snapshot-split — dropping the clause
        AND widening `_WAIVABLE_C3_RE` to `.*` reds this, the pair the body
        gate's own twin is exercised with.
        """
        from celestia_devtools.vcs.pr_gate import split_waivable

        stale = 'snapshot-gate: artifact "console" has 1 changed source path(s) but no change under crates/arona-ui-assets/dist/** — rebuild'
        blocking, waivable = split_waivable(["verify record c3=0 < 3", stale])
        assert waivable == ["verify record c3=0 < 3"]
        assert blocking == [stale]

    def test_a_payload_without_a_base_sha_is_inert_not_red(self, capsys):
        # A fixture payload (or an API that stopped sending `base.sha`) has no
        # base commit to read a manifest from: inert, and said out loud.
        pr = snapshot_payload()
        del pr["base"]["sha"]
        runner = snapshot_runner(pr, ["packages/webui/src/App.tsx"], manifest = SNAPSHOT_MANIFEST_TEXT)
        assert _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner) == 0
        assert "carries no base commit SHA" in capsys.readouterr().out

    def test_a_snapshot_refusal_never_reaches_the_merge_put(self, capsys):
        runner = snapshot_runner(snapshot_payload(), ["packages/webui/src/App.tsx"], manifest = SNAPSHOT_MANIFEST_TEXT)
        assert _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = True, runner = runner) == 1
        assert _writes(runner) == []
        capsys.readouterr()

class test_cli_accepts_the_snapshot_flags:
    def test_both_lanes_take_the_switch(self, monkeypatch):
        from celestia_devtools.vcs import pr_gate

        seen: dict = {}

        def fake_gate(repo, pr, expect_head, **kwargs):
            seen.update(kwargs)
            return 0

        monkeypatch.setattr(pr_gate, "_gate", fake_gate)

        for lane in ("check", "merge"):
            assert pr_gate.main([lane, "--repo", "o/r", "--pr", "1", "--expect-head", HEAD_SHA, "--no-snapshot-gate"]) == 0
            assert seen["snapshot_gate"] is False
            assert seen["do_merge"] is (lane == "merge")

        assert pr_gate.main(["check", "--repo", "o/r", "--pr", "1", "--expect-head", HEAD_SHA]) == 0
        assert seen["snapshot_gate"] is True

class snapshot_entry_re:
    """The body entry matcher must not read the break-glass FLAG as a waiver."""

    def test_a_flag_mention_is_not_a_waiver(self):
        grant, problems = pr_gate_module.snapshot_waiver("The merge ran with --no-snapshot-gate because the lane was red.\n")
        assert (grant is None) and (problems == [])

    def test_a_real_entry_binds_with_decoration(self):
        grant, problems = pr_gate_module.snapshot_waiver("**snapshot-gate-waiver**: the rebuild lands in the follow-up commit this merge unblocks\n")
        assert problems == []
        assert grant is not None
        assert "follow-up" in grant.reason

class test_test_boundary_gate_on_the_merge_chain:
    """The removed-test-block gate rides `gated` with its own category.

    The incident is chest #3400: a regex deleted a pin and ate the neighbouring
    `it(`. The scanner is `lint.test_boundary`; this class pins the merge-chain
    contract: a net loss without a retirement comment refuses the merge with the
    `test-boundary:` prefix, a `+` comment line releases it AND the release is
    printed, and the category is out of the waiver split so `--waiver` cannot
    reach it. MUT:tb-wire-refuses / MUT:tb-wire-releases / MUT:tb-wire-unwaivable.
    """

    EATEN = '@@ -1,4 +1,2 @@\n describe("gap", () => {\n-  it("keeps the 8px gap", () => {})\n-  it("neighbour that survived", () => {})\n })'
    RELEASED = '@@ -1,4 +1,3 @@\n describe("gap", () => {\n-  it("keeps the 8px gap", () => {})\n-  it("neighbour that survived", () => {})\n+// tests-retired: packages/vue/src/useHighlight.test.ts — the gap pin moved to the layout suite (#3400)\n })'

    def _gate(self, patch, body = None):
        pr, diff = _comment_pr(patch, body = (GOOD_BODY + GOOD_RECORD) if body is None else body)
        return _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff))

    def test_a_net_loss_without_retirement_refuses(self, capsys):
        assert self._gate(self.EATEN) == 1
        out = capsys.readouterr()
        assert ("test-boundary:" in out.err) and ("net -2" in out.err) and ("tests-retired:" in out.err)

    def test_a_retirement_comment_releases_and_is_printed(self, capsys):
        assert self._gate(self.RELEASED) == 0
        out = capsys.readouterr().out
        assert ("released packages/vue/src/useHighlight.test.ts" in out) and ("#3400" in out)
        # ONE printer: the scanner announces it, the wrapper does not repeat
        # it (the merge chain showed the line twice — seam lane).
        # MUT:release-printed-twice -- a second announcement site in pr_gate reddens the count below.
        assert len([line for line in out.splitlines() if "released packages/vue/src/useHighlight.test.ts" in line]) == 1
        # And an HONOURED release is not also announced as unused: the wrapper's
        # guard is what tells the two apart, and a log that says both is a log a
        # reader cannot trust (mut lane: dropping the guard was invisible).
        assert "unused release" not in out, out

    def test_no_test_file_change_is_a_loud_skip(self, capsys):
        pr, diff = _comment_pr("@@ -1,1 +1,1 @@\n-x\n+y\n", filename = "packages/vue/src/useHighlight.ts")
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff)) == 0
        assert "test-boundary: no test-file changes" in capsys.readouterr().out

    def test_the_no_test_boundary_flag_skips_loudly(self, capsys):
        pr, diff = _comment_pr(self.EATEN)
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff), test_boundary_gate = False) == 0
        assert "SKIPPED by --no-test-boundary" in capsys.readouterr().out

    def test_a_signed_waiver_file_cannot_reach_it(self, tmp_path, capsys):
        pr, diff = _comment_pr(self.EATEN)
        alerts = tmp_path / "_alerts"
        alerts.mkdir(exist_ok = True)
        waiver = alerts / "pr-merge-waiver-r-1.md"
        # A well-formed signed waiver: it releases the WAIVABLE families only.
        waiver.write_text(_waiver_text(), encoding = "utf-8")
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff), waiver = waiver) == 1
        assert "test-boundary:" in capsys.readouterr().err

    def test_binary_test_file_is_not_this_gates_refusal(self, capsys):
        # comment_gate owns the binary refusal and its body waiver; this gate
        # must stay silent on it or the documented waiver path is blocked.
        binary = "Binary files a/packages/vue/src/useHighlight.test.ts and b/packages/vue/src/useHighlight.test.ts differ\n"
        pr, diff = _comment_pr(binary, body = GOOD_BODY + GOOD_RECORD + "\ncomment-gate-waiver: the visual baseline PNG was regenerated by the harness; no prose in it changed\n")
        assert _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff)) == 0
        assert "test-boundary" not in capsys.readouterr().err

    def _gate_diff(self, diff, body = None):
        pr, _ = _comment_pr("", body = (GOOD_BODY + GOOD_RECORD) if body is None else body)
        return _gate("o/r", 1, "a" * 40, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff))

    def test_a_test_file_renamed_out_of_test_land_is_still_counted(self, capsys):
        # The scanner counts `-` openers on the OLD path; a new-side-only
        # pre-test printed the loud skip and PASSED the merge (adv lane S1).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/docs/notes.md\nsimilarity index 80%\nrename from packages/vue/src/useHighlight.test.ts\nrename to docs/notes.md\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/docs/notes.md\n@@ -1,2 +0,0 @@\n-  it(\"a\", () => {})\n-  it(\"b\", () => {})\n"
        assert self._gate_diff(d) == 1
        err = capsys.readouterr().err
        assert ("net -2" in err) and ("no test-file changes" not in err)

    def test_a_markerless_release_inside_a_docstring_is_still_judged(self, tmp_path, monkeypatch, capsys):
        """A bare `tests-retired:` in a Python docstring is PROSE, not a release.

        The marker is part of the predicate: with `comment_body` optional this
        line became a suppression channel neither gate honours — the comment
        gate skipped it and the test-boundary gate never even read it as a
        retirement (MUT:markerless-release-is-not-a-release -- dropping the
        `comment_body` conjunct from `is_release_line` reddens this case).
        The docstring state lives in the whole file, so the case
        runs on a REAL commit: with a stub head the gate refuses for want of a
        checkout and says nothing about the line, which is how the first
        revision of this case passed for the wrong reason.

        MUT:markerless-release-is-not-a-release -- dropping the
        `comment_body(text) is not None` conjunct from `is_release_line` turns
        this diff into "nothing to judge" (0 scanned, 0 re-counted) and the
        gate green.
        """
        before = 'def test_x():\n    """Doc.\n\n    Placeholder prose.\n    """\n\n    assert 1 == 1\n'
        after = before.replace("    Placeholder prose.\n", "    Placeholder prose.\ntests-retired: old.test.ts - measured: catches the reload\n")
        repo, head, diff = _repo_with_change(tmp_path, "tests/test_doc.py", before, after)
        # The gate resolves its checkout from the working directory, so the case
        # runs where the commit it must read actually lives.
        monkeypatch.chdir(repo)
        # The verify record names the SAME tree this diff was cut from. The
        # head-join refusal is ADDITIVE (every gate still runs), so a record
        # pinned elsewhere would only ADD a refusal; the assertion below is what
        # makes this pin load-bearing: the claim must be the ONLY refusal.
        record = GOOD_RECORD.replace("head=aaaaaaaaaaaaa", f"head={head[:13]}")
        pr, _stub = _comment_pr("", body = GOOD_BODY + record, head = {"sha": head})
        assert _gate("o/r", 1, head, allow_cjk = False, do_merge = False, runner = diff_runner(pr, diff)) == 1
        err = capsys.readouterr().err
        # The refusal is the CLAIM, not the missing-checkout one: this line is
        # prose the comment gate judged, and nothing in the diff anchors it.
        assert "catches the reload" in err, err
        # The line number too (the fixture's inserted line is the file's fifth):
        # a right verdict on a wrong line is a wrong verdict.
        assert "tests/test_doc.py:5:" in err, err
        assert "cannot judge this diff's file text" not in err, err
        assert "does not match the PR head" not in err, err

    def test_an_unused_release_is_announced_not_silent(self, capsys):
        # A release naming NO loss used to be wholly silent: any claim could
        # ride there unmentioned (adv lane S1).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,1 +1,2 @@\n describe(\"gap\", () => {\n+// tests-retired: nope.test.ts \u2014 measured: this pin catches the reload\n })\n"
        assert self._gate_diff(d) == 0
        out = capsys.readouterr().out
        assert ("unused release for nope.test.ts" in out) and ("catches the reload" in out)

    def test_a_comment_marker_the_sibling_honours_is_exempt_here_too(self, capsys):
        # `--`/`;`/`<!--` were honoured by test_boundary and not exempted by
        # comment_gate: ONE predicate now (adv lane S3).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,2 +1,2 @@\n+-- tests-retired: packages/vue/src/useHighlight.test.ts \u2014 the gap pin moved (#3400)\n-  it(\"keeps the 8px gap\", () => {})\n })\n"
        assert self._gate_diff(d) == 0

    def test_the_release_line_does_not_shift_the_window(self, capsys):
        # A claim AFTER the release line must still report its TRUE line: the
        # release line stays in the walk (blanking it shifted every later
        # anchor by one — mut lane F2, only reachable when the fixture puts a
        # line after the release).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,2 +1,4 @@\n describe(\"gap\", () => {\n+// tests-retired: packages/vue/src/useHighlight.test.ts \u2014 the gap pin moved (#3400)\n+// measured: this pin catches the reload\n-  it(\"keeps the 8px gap\", () => {})\n })\n"
        assert self._gate_diff(d) == 1
        err = capsys.readouterr().err
        # The LINE, not just the text: blanking the release line out of the
        # window shifted every later anchor by one and the text alone could not
        # see it (mut lane F2). The claim is the third line of the new file.
        assert "useHighlight.test.ts:3" in err, err
        assert "measured: this pin catches the reload" in err

    def test_a_truncated_diff_is_refused(self, capsys):
        # GitHub truncates a large PR's diff; counting blocks in half a diff
        # would miss a real loss (false green — mut lane F3).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,2 +1,1 @@\n describe(\"gap\", () => {\n-  it(\"keeps the 8px gap\", () => {})\n[truncated 4000 lines]\n"
        assert self._gate_diff(d) == 1
        assert "truncated" in capsys.readouterr().err
        # This gate's OWN guard, asked directly: the chain-level assertion above
        # cannot see it, because the comment gate reads the same diff and refuses
        # it too — deleting this guard kept that case green (F3).
        pr, _stub = _comment_pr("", body = GOOD_BODY + GOOD_RECORD)
        problems = pr_gate_module.test_boundary_problems("o/r", 1, "a" * 40, runner = diff_runner(pr, d))
        assert any(("test-boundary:" in problem) and ("truncated" in problem) for problem in problems), problems

    #: The openers :func:`comment_gate.comment_body` accepts. The release
    #: predicate must accept EVERY one of them when the declaration follows
    #: directly: its own opener set is a subset of comment_body's (a comment
    #: opener the regex does not know is still a comment, and is judged as
    #: prose — fail-closed), never the other way round (MUT:opener-dropped --
    #: removing any opener from `_RELEASE_OPENER` reddens the loop below).
    #: (Mirrors :data:`comment_gate._DOCSTRING` exactly: a string prefix is
    #: accepted before `"""` and not before `'''` — the cross-check found it.)
    RELEASE_OPENERS = ("//", "/*", "/**", "*/", "*", "#", "--", ";", "<!--", "\"\"\"", "'''", "r\"\"\"")

    def test_release_openers_follow_comment_body(self):
        # Both directions, every opener: a release line IS a comment and IS a
        # release; a sentence that only mentions the notation is a comment and
        # is NOT a release (the substring match this pins exempted it — mut
        # lane); a line with no opener is prose on both counts (adv lane).
        for opener in self.RELEASE_OPENERS:
            release = f"{opener} tests-retired: packages/vue/src/useHighlight.test.ts \u2014 the gap pin moved (#3400)"
            # Four prose shapes, every one a comment and none a release: a
            # mention, the full record after other prose (not at the start), a
            # marker with no path or separator, and an ASCII ` -- ` where the
            # dash belongs (adv lane: the last two were exempted and honoured
            # by nobody — both gates silent).
            prose_shapes = (f"{opener} measured: this pin catches the reload; tests-retired: is the notation, not an anchor", f"{opener} see tests-retired: packages/vue/src/useHighlight.test.ts \u2014 the gap pin moved", f"{opener} tests-retired: the guard catches the reload only when the cache is cold", f"{opener} tests-retired: packages/vue/src/useHighlight.test.ts -- the gap pin moved", f"{opener} tests-retired:", f"{opener} tests-retired: \u2014 the guard catches the reload", f"{opener} tests-retired:\t\u2014 the guard catches the reload", f"{opener} tests-retired: \u200b\u2014 the guard catches the reload", f"{opener} tests-retired: \u00ad \u2014 the guard catches the reload")

            for prose in prose_shapes:
                assert comment_gate.comment_body(prose) is not None, prose
                assert not comment_gate.is_release_line(prose), prose
                assert comment_gate.release_records(prose) == [], prose

            assert comment_gate.comment_body(release) is not None, opener
            assert comment_gate.is_release_line(release), opener
            assert comment_gate.release_records(release) == [("packages/vue/src/useHighlight.test.ts", "the gap pin moved (#3400)")], opener

        bare = "tests-retired: packages/vue/src/useHighlight.test.ts \u2014 the gap pin moved (#3400)"
        assert comment_gate.comment_body(bare) is None
        assert not comment_gate.is_release_line(bare)

        # The path has to NAME something a reader can see: judged by code-point
        # class, so the whole zero-width family is out at once, while a real
        # name that merely carries a mark (a decomposed accent, an emoji ZWJ)
        # still names a file.
        for invisible in ("\u200b", "\u00ad", "\u0300", "\u2060", "\u20dd", "\u0007"):
            assert not comment_gate._names_a_file(invisible), repr(invisible)

        for named in ("a\u200b", "e\u0301", "\U0001f469\u200d\U0001f4bb.test.ts", "x", "\u2800"):
            assert comment_gate._names_a_file(named), repr(named)

    def test_a_comment_that_only_mentions_the_notation_is_still_judged(self, capsys):
        # The release exemption is for the declaration, not for the words: a
        # claim that merely cites `tests-retired:` mid-sentence used to be
        # exempted from the scan and pass without a word (mut lane on the delta).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,2 +1,3 @@\n describe(\"gap\", () => {\n+// measured: this pin catches the reload; tests-retired: is the notation, not an anchor\n })\n"
        assert self._gate_diff(d) == 1
        out = capsys.readouterr()
        assert "catches the reload" in out.err, out.err
        # And it is not a release on the sibling's side either: nothing to announce.
        assert "unused release" not in out.out, out.out

    def test_a_malformed_release_line_is_judged_not_exempted(self, capsys):
        # A comment that starts with the marker but is not a record is prose:
        # no separator at all, or a separator with NO path (a lone space used to
        # be the whole path — adv lane, second delta). Exempted from the claim
        # scan before the record was shared, and honoured by nobody, such lines
        # passed both gates without a word.
        for line in ("// tests-retired: the guard catches the reload only when the cache is cold", "// tests-retired: \u2014 the guard catches the reload only when the cache is cold", "// tests-retired:\t\u2014 the guard catches the reload only when the cache is cold", "// tests-retired: \u200b\u2014 the guard catches the reload only when the cache is cold", "// tests-retired: \u00ad \u2014 the guard catches the reload only when the cache is cold"):
            capsys.readouterr()
            d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,2 +1,3 @@\n describe(\"gap\", () => {\n+" + line + "\n })\n"
            assert self._gate_diff(d) == 1, line
            out = capsys.readouterr()
            assert "catches the reload" in out.err, (line, out.err)
            # And it is not a release on the sibling's side either: nothing to announce.
            assert ("released" not in out.out) and ("unused release" not in out.out), (line, out.out)

    def test_a_release_with_the_wrong_separator_releases_nothing(self, capsys):
        # The sibling's side of the shared record: ` -- ` is not the dash, so
        # this line is prose (judged above) AND no release — a real loss stays
        # refused. Two regexes could drift here; one cannot.
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,4 +1,3 @@\n describe(\"gap\", () => {\n-  it(\"keeps the 8px gap\", () => {})\n-  it(\"neighbour that survived\", () => {})\n+// tests-retired: packages/vue/src/useHighlight.test.ts -- the gap pin moved (#3400)\n })\n"
        assert self._gate_diff(d) == 1
        out = capsys.readouterr()
        assert "net -2" in out.err, out.err
        assert "released packages/vue/src/useHighlight.test.ts" not in out.out, out.out

    def test_an_outright_test_file_deletion_is_announced_not_counted(self, capsys):
        # Whole-file deletion is outside the scanner's scope (#438) — but git
        # splits a low-similarity rename into delete+add, so a test file moved
        # out of test-land arrives in exactly this shape and used to pass the
        # chain without printing a word (adv lane). Out of scope is announced.
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\ndeleted file mode 100644\n--- a/packages/vue/src/useHighlight.test.ts\n+++ /dev/null\n@@ -1,3 +0,0 @@\n describe(\"gap\", () => {\n-  it(\"keeps the 8px gap\", () => {})\n-  it(\"neighbour that survived\", () => {})\n })\n"
        assert self._gate_diff(d) == 0
        out = capsys.readouterr()
        assert "packages/vue/src/useHighlight.test.ts deleted outright" in out.out, out
        assert "whole-file deletion is outside this gate's scope" in out.out, out
        # And it is not dressed up as either kind of release.
        assert ("released" not in out.out) and ("unused release" not in out.out), out.out

    def test_a_context_release_line_still_anchors_a_neighbouring_claim(self, capsys):
        # A CONTEXT line is geometry and stays in the window (the `CONTEXT_MARK`
        # clause of the kept filter): it can still anchor a claim beside it,
        # exactly as any other context comment can. Exempting it from the
        # window along with the added release lines removed that anchor (mut
        # lane B5 — no test went red until this one).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,2 +1,3 @@\n describe(\"gap\", () => {\n+// measured: this pin catches the reload\n // tests-retired: docs/old.test.ts \u2014 MUT:ctx-pin moved with the suite\n })\n"
        assert self._gate_diff(d) == 0
        out = capsys.readouterr()
        assert "catches the reload" not in out.err, out.err

    def test_a_net_zero_path_with_a_release_is_announced_as_unused(self, capsys):
        # The wrapper's guard has two halves: `path not in losses` AND `net <= 0`.
        # One removed and one added block is no loss, so the release names
        # nothing: it is announced as unused, never as released.
        # MUT:net-half-dropped -- dropping `or (losses[path].net <= 0)` from the
        # wrapper guard silences this announcement (mut lane B8 found it unpinned).
        d = "diff --git a/packages/vue/src/useHighlight.test.ts b/packages/vue/src/useHighlight.test.ts\n--- a/packages/vue/src/useHighlight.test.ts\n+++ b/packages/vue/src/useHighlight.test.ts\n@@ -1,3 +1,3 @@\n describe(\"gap\", () => {\n-  it(\"keeps the 8px gap\", () => {})\n+  it(\"keeps the 8px gap and the frame\", () => {})\n+// tests-retired: packages/vue/src/useHighlight.test.ts \u2014 the gap pin moved to the layout suite (#3400)\n })\n"
        assert self._gate_diff(d) == 0
        out = capsys.readouterr().out
        assert "unused release for packages/vue/src/useHighlight.test.ts" in out, out
        assert "released packages/vue/src/useHighlight.test.ts" not in out, out

# ── lock dual generation: refuse only what the PR introduces ─────────────────
#
# The 2026-12-27 ruling put `family-versions --lock-only` in the merge chain and
# narrowed it in one breath: refuse the dual generations a pull request
# INTRODUCES, report the ones that were already there. The second half is the
# whole design. The live dual generations in this family come from crates.io (a
# published crate pins the older line), so no consumer PR can clear them — and a
# gate that refused them would be red on trunk and would teach the lane to
# break-glass on every merge.
#
# What these cases pin, one mechanical claim each:
#   * a finding at the head but NOT at the base refuses, naming the crate and
#     BOTH generations (MUT:lock-delta-blind — refusing every head finding);
#   * a finding at BOTH ends is reported and the merge passes (the same mutant,
#     other direction: this is the criterion the slice exists for);
#   * the verdict is the INCREMENT, not the head: a second crate split beside a
#     pre-existing one refuses for the new one only, and a third generation
#     beside a pre-existing pair is new too even though the subject is unchanged
#     (MUT:lock-key-subject-only — keying the comparison by subject alone);
#   * both commits are read, by ref (MUT:lock-single-ref — answering one ref
#     for both sides makes every comparison vacuous);
#   * both files are judged (Cargo.lock and pnpm-lock.yaml), and only the
#     dual-generation KIND is refused (MUT:lock-kind-blind — a below-the-family-
#     line resolution is reported by the CLI and is not this gate to refuse);
#   * nothing at either end is a LOUD skip (MUT:lock-skip-silent), a lockfile
#     that did not parse refuses rather than certifying an empty set
#     (MUT:lock-unreadable-skip), and --no-lock-dual-generation says so in the
#     log (MUT:lock-break-glass-silent);
#   * the category is out of the waiver split (MUT:lock-waivable, exercised with
#     a widened regex the way the body gate twin is), so the signed --waiver
#     file cannot reach it — and there is no PR-body entry at all.
ONE_GENERATION_CARGO = """version = 4

[[package]]
name = "kirino"
version = "0.7.2"
source = "registry+https://github.com/rust-lang/crates.io-index"
"""

TWO_GENERATION_CARGO = ONE_GENERATION_CARGO + """
[[package]]
name = "kirino"
version = "0.6.5"
source = "git+https://github.com/celestia-island/kirino.git?branch=master#abc"
"""

#: The same subject as TWO_GENERATION_CARGO, one generation further out: the
#: comparison has to notice the MESSAGE changed, not just the crate.
THREE_GENERATION_CARGO = TWO_GENERATION_CARGO + """
[[package]]
name = "kirino"
version = "0.8.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
"""

#: A pre-existing split in one crate plus a fresh one in another.
PRE_EXISTING_PLUS_NEW_CARGO = TWO_GENERATION_CARGO + """
[[package]]
name = "plana-celestia-types"
version = "0.6.1"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "plana-celestia-types"
version = "0.7.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
"""

ONE_GENERATION_PNPM = """lockfileVersion: '9.0'
importers:
  packages/webui:
    dependencies:
      '@celestia-island/hikari':
        specifier: ^0.55
        version: 0.55.603
"""

TWO_GENERATION_PNPM = """lockfileVersion: '9.0'
importers:
  packages/webui:
    dependencies:
      '@celestia-island/hikari':
        specifier: ^0.55
        version: 0.55.603
  packages/legacy:
    dependencies:
      '@celestia-island/hikari':
        specifier: ^0.40
        version: 0.40.27
"""

#: Below the family line but only ONE generation: a real CLI finding, and not
#: the shape this gate refuses.
BELOW_LINE_PNPM = """lockfileVersion: '9.0'
importers:
  packages/legacy:
    dependencies:
      '@celestia-island/hikari':
        specifier: ^0.40
        version: 0.40.27
"""

def _lock_locks(*, base_cargo = None, head_cargo = None, base_pnpm = None, head_pnpm = None) -> dict:
    pairs = {("Cargo.lock", BASE_SHA): base_cargo, ("Cargo.lock", HEAD_SHA): head_cargo, ("pnpm-lock.yaml", BASE_SHA): base_pnpm, ("pnpm-lock.yaml", HEAD_SHA): head_pnpm}
    return {key: text for key, text in pairs.items() if text is not None}

def _lock_pr(*, base_sha = BASE_SHA, head_sha = HEAD_SHA, body = None) -> dict:
    return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "head": {"sha": head_sha, "ref": "lock-dual-gate"}, "base": {"ref": "master", "sha": base_sha}, "body": body if body is not None else GOOD_BODY + GOOD_RECORD}

class lock_runner:
    """A gh stub answering the payload, the diff, the file list and the lockfiles.

    The contents endpoint is keyed by PATH *and* REF, because that key is the
    judgement: a stub that answered whatever ref it was handed would let a
    head-side read stand in for the base read, the gate would compare one tree
    with itself, and every case would pass for the wrong reason
    (MUT:lock-single-ref).
    """

    def __init__(self, pr, *, locks = None, status = 200, diff = None, compare = None):
        self.pr = pr
        #: {(path, ref): text}; a key that is missing answers 404.
        self.locks = dict(locks or {})
        self.status = status
        self.diff = diff if diff is not None else _diff_for("@@ -1,1 +1,1 @@\n-x\n+y\n", filename = "packages/vue/src/useHighlight.ts")
        self.compare = compare if compare is not None else {"status": "identical", "behind_by": 0, "ahead_by": 0}
        self.calls: list[tuple] = []

    def __call__(self, cmd, **kwargs):
        argv = [str(part) for part in cmd]
        accepted = ""

        for index, part in enumerate(argv):
            if (part == "-H") and ((index + 1) < len(argv)):
                accepted = argv[index + 1]

        joined = " ".join(argv)
        self.calls.append(tuple(argv))

        class _response:
            returncode = 0
            stdout = ""
            stderr = ""

        probe = _response()

        if "/contents/" in joined:
            path = re.search(r"/contents/([^?\s]+)", joined).group(1)
            matched = re.search(r"(?:[?&])ref=([0-9a-f]+)", joined)
            text = self.locks.get((path, matched.group(1) if matched else ""))

            if (self.status != 200) or (text is None):
                probe.returncode = 1
                probe.stdout = f"HTTP/2.0 {self.status if self.status != 200 else 404} Not Found\n\n" + json.dumps({"message": "Not Found"})
            else:
                probe.stdout = "HTTP/2.0 200 OK\n\n" + text

            return probe

        if accepted and ("vnd.github.diff" in accepted):
            probe.stdout = "HTTP/2.0 200 OK\n\n" + self.diff
            return probe

        if "/files" in joined:
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps([{"filename": "packages/vue/src/useHighlight.ts"}])
            return probe

        if "/compare/" in joined:
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.compare)
            return probe

        if "/pulls/" in joined:
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.pr)
            return probe

        raise AssertionError(f"unexpected gh call: {argv}")

class test_lock_dual_generation_on_the_merge_chain:
    def _gate(self, *, base_cargo = ONE_GENERATION_CARGO, head_cargo = ONE_GENERATION_CARGO, base_pnpm = None, head_pnpm = None, status = 200, **kwargs):
        runner = lock_runner(_lock_pr(), locks = _lock_locks(base_cargo = base_cargo, head_cargo = head_cargo, base_pnpm = base_pnpm, head_pnpm = head_pnpm), status = status)
        return _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner, **kwargs), runner

    def test_a_dual_generation_this_pr_adds_refuses_by_name(self, capsys):
        # MUT:lock-delta-blind -- treating "the head has a dual generation" as
        # the refusal reddens the pre-existing case below; this is its positive.
        rc, _runner = self._gate(head_cargo = TWO_GENERATION_CARGO)
        assert rc == 1
        err = capsys.readouterr().err
        assert "lock-dual-generation:" in err, err
        assert "kirino" in err, err
        # BOTH generations, read off the lock itself: a refusal that names one
        # side of the split is a refusal a reader cannot act on.
        assert ("0.6.5" in err) and ("0.7.2" in err), err
        assert "this PR introduces it" in err, err

    def test_a_dual_generation_the_base_already_had_is_reported_not_refused(self, capsys):
        """THE criterion of this slice: already-there must not block a merge.

        MUT:lock-delta-blind -- changing the refusal to every head finding (that
        is, refusing what the base carries too) reddens exactly this case, and it
        is the mutant the ruling exists to prevent: the live dual generations in
        this family are upstream-caused.
        """
        rc, _runner = self._gate(base_cargo = TWO_GENERATION_CARGO, head_cargo = TWO_GENERATION_CARGO)
        assert rc == 0
        out = capsys.readouterr()
        assert "pre-existing, upstream-caused" in out.out, out.out
        assert "lock-dual-generation:" not in out.err, out.err

    def test_only_the_newly_split_crate_is_refused(self, capsys):
        # Same tree, one more split added by the PR: the pre-existing crate is
        # still reported and the refusal names the NEW one only.
        rc, _runner = self._gate(base_cargo = TWO_GENERATION_CARGO, head_cargo = PRE_EXISTING_PLUS_NEW_CARGO)
        assert rc == 1
        out = capsys.readouterr()
        assert "plana-celestia-types" in out.err, out.err
        assert ("0.6.1" in out.err) and ("0.7.0" in out.err), out.err
        assert "pre-existing, upstream-caused" in out.out, out.out
        assert "kirino now resolves" not in out.err, out.err

    def test_a_third_generation_in_the_same_lock_is_new_too(self, capsys):
        # The subject is unchanged (kirino @ Cargo.lock) and the MESSAGE is not:
        # keying the comparison by subject alone makes this merge green.
        # MUT:lock-key-subject-only.
        rc, _runner = self._gate(base_cargo = TWO_GENERATION_CARGO, head_cargo = THREE_GENERATION_CARGO)
        assert rc == 1
        assert "0.8.0" in capsys.readouterr().err

    def test_both_commits_are_read_by_ref(self, capsys):
        # MUT:lock-single-ref -- answering one ref for both sides makes every
        # comparison vacuous, so the two reads are pinned by name.
        runner = lock_runner(_lock_pr(), locks = _lock_locks(base_cargo = ONE_GENERATION_CARGO, head_cargo = TWO_GENERATION_CARGO))
        assert _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner) == 1
        reads = [call for call in runner.calls if "/contents/Cargo.lock" in " ".join(call)]
        assert any(f"ref={BASE_SHA}" in " ".join(call) for call in reads), reads
        assert any(f"ref={HEAD_SHA}" in " ".join(call) for call in reads), reads
        capsys.readouterr()

    def test_a_lockfile_the_pr_adds_is_compared_against_nothing(self, capsys):
        # The base has no Cargo.lock at all: every generation in the new file is
        # new to this PR, and the log says so before the refusal.
        rc, _runner = self._gate(base_cargo = None, head_cargo = TWO_GENERATION_CARGO)
        assert rc == 1
        out = capsys.readouterr()
        assert "exists only at this head" in out.out, out.out
        assert "lock-dual-generation:" in out.err, out.err

    def test_no_dual_generation_at_either_end_is_a_loud_skip(self, capsys):
        # NO lockfile change at all: the gate says what it compared rather than
        # certifying silence. MUT:lock-skip-silent.
        rc, _runner = self._gate()
        assert rc == 0
        out = capsys.readouterr()
        assert "no dependency resolves to two generations" in out.out, out.out
        assert "Cargo.lock" in out.out, out.out

    def test_a_repository_with_no_root_lockfile_is_a_loud_skip(self, capsys):
        # A Python-only repository has nothing here: inert, and said out loud, so
        # that "no lockfile" can never read as "no dual generation".
        rc, _runner = self._gate(base_cargo = None, head_cargo = None)
        assert rc == 0
        assert "no root lockfile to compare" in capsys.readouterr().out

    def test_the_pnpm_lock_is_judged_too(self, capsys):
        # The Cargo side is pinned by the cases above; a regression here would
        # leave the Node half of every PR unjudged.
        rc, _runner = self._gate(base_pnpm = ONE_GENERATION_PNPM, head_pnpm = TWO_GENERATION_PNPM)
        assert rc == 1
        err = capsys.readouterr().err
        assert "@celestia-island/hikari" in err, err
        # The pnpm shape speaks in LINES (the module groups lock findings by
        # major.minor, which is the generation identity it judges), and the
        # importers that disagree are named beside them.
        assert ("0.40" in err) and ("0.55" in err), err
        assert ("packages/legacy" in err) and ("packages/webui" in err), err

    def test_a_below_the_line_resolution_is_not_this_gate_to_refuse(self, capsys):
        # family-versions --lock-only reports "the lock resolves 0.40.27 while
        # the family line is 0.55", and that is NOT a dual generation: the kind
        # filter is what keeps the gate name true. MUT:lock-kind-blind.
        rc, _runner = self._gate(base_pnpm = ONE_GENERATION_PNPM, head_pnpm = BELOW_LINE_PNPM)
        assert rc == 0
        out = capsys.readouterr()
        assert "no dependency resolves to two generations" in out.out, out.out
        assert "lock-dual-generation:" not in out.err, out.err

    def test_a_lockfile_that_did_not_parse_refuses(self, capsys):
        # An empty comparison is not a clean one: the text was never read.
        # MUT:lock-unreadable-skip.
        rc, _runner = self._gate(head_cargo = "[[package]\nname = \"kirino\"\n")
        assert rc == 1
        err = capsys.readouterr().err
        assert "did not parse" in err, err
        assert "MERGE REFUSED" in err, err

    def test_an_unreadable_lockfile_refuses_blind(self, capsys):
        # A 500 is not "the file is absent": refusing blind is the only honest
        # answer, and it must not be dressed up as a skip.
        rc, _runner = self._gate(status = 500)
        assert rc == 1
        assert "refusing rather than comparing a lockfile nobody read" in capsys.readouterr().err

    def test_a_payload_without_a_base_sha_is_inert(self, capsys):
        # A fixture payload (or an API that stopped sending base.sha) has no base
        # to compare against: inert, and said out loud.
        runner = lock_runner(_lock_pr(base_sha = ""), locks = _lock_locks(head_cargo = TWO_GENERATION_CARGO))
        assert _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner) == 0
        assert "carries no base commit SHA" in capsys.readouterr().out

    def test_the_break_glass_flag_skips_loudly(self, capsys):
        # MUT:lock-break-glass-silent -- dropping the printed skip line makes an
        # unrecorded break-glass a green line that certifies nothing.
        rc, _runner = self._gate(head_cargo = TWO_GENERATION_CARGO, lock_dual_generation_gate = False)
        assert rc == 0
        assert "SKIPPED by --no-lock-dual-generation" in capsys.readouterr().out

    def test_a_signed_waiver_file_cannot_reach_it(self, tmp_path, capsys):
        # The waivable set of the signed file stays c3 < 3: a dual generation
        # this merge would introduce is not an exception anyone can buy.
        alerts = tmp_path / "_alerts"
        alerts.mkdir(exist_ok = True)
        waiver = alerts / "pr-merge-waiver-r-1.md"
        waiver.write_text(_waiver_text(), encoding = "utf-8")
        runner = lock_runner(_lock_pr(), locks = _lock_locks(base_cargo = ONE_GENERATION_CARGO, head_cargo = TWO_GENERATION_CARGO))
        assert _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner, waiver = waiver) == 1
        assert "lock-dual-generation:" in capsys.readouterr().err

    def test_the_category_is_never_waivable(self, monkeypatch):
        # The callee-side guard, exercised the way the body gate twin is: with
        # the regex widened so that the generic branch cannot be what blocks it,
        # the category clause in split_waivable is the only thing left.
        # MUT:lock-waivable -- dropping that clause reddens this pair.
        monkeypatch.setattr(pr_gate_module, "_WAIVABLE_C3_RE", re.compile(r"^(?:verify record c3=(?P<c3>\d+) < 3|lock-dual-generation: )"))
        stale = "lock-dual-generation: this PR introduces it — kirino now resolves to more than one generation (kirino @ Cargo.lock: the lock links 0.6.5, 0.7.2 of the same crate)"
        blocking, waivable = pr_gate_module.split_waivable(["verify record c3=0 < 3", stale])
        assert waivable == ["verify record c3=0 < 3"]
        assert blocking == [stale]

    def test_every_category_held_out_of_the_waiver_split_stays_blocking(self, monkeypatch):
        """One list, so a member without the callee-side clause is red here.

        The regex is widened to match everything, which is the shape a sloppy
        future edit produces; every category that rides `gated` must still come
        back blocking. The artifact gate is left out on purpose: its refusals
        ride `gated`, and this list is about the categories reaching `problems`.
        """
        monkeypatch.setattr(pr_gate_module, "_WAIVABLE_C3_RE", re.compile(r"^(?:verify record c3=(?P<c3>\d+) < 3|.*)$"))
        categories = (pr_gate_module.COMMENT_GATE_CATEGORY, pr_gate_module.BODY_GATE_CATEGORY, pr_gate_module.LOCKFILE_GATE_CATEGORY, pr_gate_module.SNAPSHOT_GATE_CATEGORY, pr_gate_module.JSX_TEXT_GATE_CATEGORY, pr_gate_module.TEST_BOUNDARY_CATEGORY, pr_gate_module.LOCK_DUAL_GENERATION_CATEGORY, pr_gate_module.MERGED_CHECK_CATEGORY)

        for category in categories:
            shaped = f"{category}: verify record c3=0 < 3"
            blocking, waivable = pr_gate_module.split_waivable([shaped])
            assert (blocking, waivable) == ([shaped], []), category

class test_cli_accepts_the_lock_dual_generation_flag:
    def test_both_lanes_take_the_switch(self, monkeypatch):
        seen: dict = {}

        def fake_gate(repo, pr, expect_head, **kwargs):
            seen.update(kwargs)
            return 0

        monkeypatch.setattr(pr_gate_module, "_gate", fake_gate)

        for lane in ("check", "merge"):
            assert pr_gate_module.main([lane, "--repo", "o/r", "--pr", "1", "--expect-head", HEAD_SHA, "--no-lock-dual-generation"]) == 0
            assert seen["lock_dual_generation_gate"] is False
            assert seen["do_merge"] is (lane == "merge")

        assert pr_gate_module.main(["check", "--repo", "o/r", "--pr", "1", "--expect-head", HEAD_SHA]) == 0
        assert seen["lock_dual_generation_gate"] is True

    def test_the_switch_is_in_the_help_text(self, capsys):
        # A break-glass flag a human cannot find in --help is not a channel.
        with pytest.raises(SystemExit):
            pr_gate_module.main(["check", "--help"])

        assert "--no-lock-dual-generation" in capsys.readouterr().out

#: A declaration line the body gate also accepts (the inline-code command is its
#: source). Used by the merged-check gate tests as the clean, declared body.
MERGED_DECL = "merged-check: `cargo check --workspace --tests` on master@base+head\n"

def merged_payload(body = None, *, base_sha = BASE_SHA, head = HEAD_SHA):
    body_text = body if body is not None else GOOD_BODY + MERGED_DECL + GOOD_RECORD
    return {"state": "open", "mergeable": True, "title": GOOD_TITLE, "head": {"sha": head, "ref": "merged-check-gate"}, "base": {"ref": "master", "sha": base_sha}, "body": body_text}

class merged_runner:
    """A gh stub answering the payload, diff/files/contents reads and the compare.

    The compare answer is DIRECTION-SENSITIVE like the real API: comparing
    ``<branch>...<base>`` answers ``behind_by == behind`` while the reversed
    ``<base>...<branch>`` answers ``ahead_by == behind, behind_by == 0``. A gate
    that reverts the operand order and still reads ``behind_by`` therefore sees
    lag 0 and goes green — the exact silence this test forbids
    (MUT:merged-check-compare-direction). ``branch`` is the target base branch
    (``--base``, default ``master``); any other compare endpoint answers 404
    like GitHub does for a branch the repository does not have.
    """

    def __init__(self, pr, *, behind = 0, compare_status = 200, compare_payload = None, transport_error = False, base = "master", error_message = "boom"):
        self.pr = pr
        self.base = base
        self.behind = behind
        self.compare_status = compare_status
        self.compare_payload = compare_payload
        self.transport_error = transport_error
        self.error_message = error_message
        self.calls: list[tuple] = []

    def __call__(self, cmd, **kwargs):
        argv = [str(part) for part in cmd]
        accepted = ""

        for index, part in enumerate(argv):
            if (part == "-H") and ((index + 1) < len(argv)):
                accepted = argv[index + 1]

        joined = " ".join(argv)
        self.calls.append(tuple(argv))

        class _response:
            returncode = 0
            stdout = ""
            stderr = ""

        probe = _response()

        if accepted and ("vnd.github.diff" in accepted):
            probe.stdout = "HTTP/2.0 200 OK\n\n" + NEUTRAL_DIFF
            return probe

        if "/files" in joined:
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps([{"filename": "docs/readme.md"}])
            return probe

        if "/contents/" in joined:
            probe.returncode = 1
            probe.stdout = "HTTP/2.0 404 Not Found\n\n" + json.dumps({"message": "Not Found"})
            return probe

        if "/compare/" in joined:
            if self.transport_error:
                probe.returncode = 1
                probe.stderr = "Get https://api.github.com: TLS handshake timeout"
                return probe

            if self.compare_status != 200:
                probe.returncode = 1
                probe.stdout = f"HTTP/2.0 {self.compare_status} Error\n\n" + json.dumps({"message": self.error_message})
                return probe

            if self.compare_payload is not None:
                probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.compare_payload)
                return probe

            if f"/compare/{self.base}...{BASE_SHA}" in joined:
                answer = {"status": "behind" if self.behind else "identical", "ahead_by": 0, "behind_by": self.behind}
            elif f"/compare/{BASE_SHA}...{self.base}" in joined:
                answer = {"status": "ahead" if self.behind else "identical", "ahead_by": self.behind, "behind_by": 0}
            else:
                probe.returncode = 1
                probe.stdout = "HTTP/2.0 404 Not Found\n\n" + json.dumps({"message": "Not Found"})
                return probe

            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(answer)
            return probe

        if "/pulls/" in joined:
            probe.stdout = "HTTP/2.0 200 OK\n\n" + json.dumps(self.pr)
            return probe

        raise AssertionError(f"unexpected gh call: {argv}")

class test_merged_check_gate_on_the_merge_chain:
    def _gate(self, runner, **kwargs):
        return _gate("o/r", 1, HEAD_SHA, allow_cjk = False, do_merge = False, runner = runner, **kwargs)

    def test_a_lagging_base_without_a_declaration_refuses(self, capsys):
        # MUT:merged-check-behind-ignored -- treating behind_by 1 as "no lag"
        # (behind_by <= 1) makes this lagging base with no declaration green.
        runner = merged_runner(merged_payload(body = GOOD_BODY + GOOD_RECORD), behind = 1)
        assert self._gate(runner) == 1
        err = capsys.readouterr().err
        assert "merged-check-gate:" in err, err
        assert "behind" in err, err
        assert "1 commit(s)" in err, err
        assert "merged-check:" in err, err
        assert "L14688" in err, err

    def test_the_compare_direction_matches_the_real_api_semantics(self, capsys):
        # MUT:merged-check-compare-direction -- flipping the URL to
        # `<base>...master` while still reading behind_by makes the runner answer
        # behind_by 0 and this refusal green.
        runner = merged_runner(merged_payload(body = GOOD_BODY + GOOD_RECORD), behind = 1)
        assert self._gate(runner) == 1
        capsys.readouterr()
        compares = [call for call in runner.calls if "/compare/" in " ".join(call)]
        assert any(f"compare/master...{BASE_SHA}" in " ".join(call) for call in compares), compares

    def test_a_main_base_repo_compares_against_main(self, capsys):
        # MUT:merged-check-base-ignored -- hardcoding master instead of the
        # --base value answers 404 for a main-only repository and this refusal
        # names master instead of main.
        pr = merged_payload(body = GOOD_BODY + GOOD_RECORD)
        pr["base"]["ref"] = "main"
        runner = merged_runner(pr, behind = 1, base = "main")
        assert self._gate(runner, base = "main") == 1
        err = capsys.readouterr().err
        assert "1 commit(s) behind main" in err, err
        assert "through the GitHub API" not in err, err
        compares = [call for call in runner.calls if "/compare/" in " ".join(call)]
        assert any(f"compare/main...{BASE_SHA}" in " ".join(call) for call in compares), compares
        assert not any(f"compare/master...{BASE_SHA}" in " ".join(call) for call in compares), compares

    def test_a_declared_merged_tree_compile_passes(self, capsys):
        # MUT:merged-check-declaration-ignored -- a gate that never accepts the
        # declaration (or demands an exact wording) reddens this accepted body.
        runner = merged_runner(merged_payload(), behind = 3)
        assert self._gate(runner) == 0
        out = capsys.readouterr().out
        assert "3 commit(s) behind" in out, out
        assert "body declares" in out, out
        assert "merged-check:" in out, out

    def test_an_empty_declaration_refuses(self, capsys):
        # MUT:merged-check-empty-accepted -- counting an empty merged-check line
        # as a declaration leaves the merged tree uncompiled yet green.
        runner = merged_runner(merged_payload(body = GOOD_BODY + "merged-check:\n" + GOOD_RECORD), behind = 2)
        assert self._gate(runner) == 1
        err = capsys.readouterr().err
        assert "empty" in err, err
        assert "behind" in err, err
        assert "L14688" in err, err

    def test_a_zero_width_only_declaration_refuses(self, capsys):
        # MUT:merged-check-empty-accepted -- zero-width characters are invisible,
        # so a reason of only them must be empty to the declaration check.
        runner = merged_runner(merged_payload(body = GOOD_BODY + "merged-check: \u200b\n" + GOOD_RECORD), behind = 2)
        assert self._gate(runner) == 1
        assert "empty" in capsys.readouterr().err

    def test_only_an_indented_mention_refuses(self, capsys):
        # MUT:merged-check-indented-accepted -- counting an indented template line
        # as a declaration lets a copied template stand in for a compile.
        runner = merged_runner(merged_payload(body = GOOD_BODY + "    merged-check: `cargo check` on the merged tree\n" + GOOD_RECORD), behind = 2)
        assert self._gate(runner) == 1
        assert "no 'merged-check:' entry" in capsys.readouterr().err

    def test_the_shared_helper_keeps_indented_lines_out_of_both_channels(self):
        # MUT:prose-entry-helper-indented -- dropping the indentation guard in
        # _prose_entries turns an indented waiver line into a grant and an
        # indented mention into a declaration, reddening both assertions.
        grant, problems = pr_gate_module.comment_waiver(GOOD_BODY + "    comment-gate-waiver: this indented line has enough characters\n")
        assert grant is None, grant
        assert any("indented code block" in problem for problem in problems), problems
        assert pr_gate_module.merged_check_declaration(GOOD_BODY + "    merged-check: this indented line is a template\n") is None

    def test_a_fenced_declaration_is_a_template(self, capsys):
        # MUT:merged-check-fenced-accepted -- a fenced code block is a template,
        # not evidence the merged tree was compiled.
        runner = merged_runner(merged_payload(body = GOOD_BODY + "```\nmerged-check: `cargo check` on the merged tree\n```\n" + GOOD_RECORD), behind = 2)
        assert self._gate(runner) == 1
        assert "no 'merged-check:' entry" in capsys.readouterr().err

    def test_a_declaration_with_an_unrelated_unclosed_fence_passes(self, capsys):
        # MUT:merged-check-fence-naive -- an 'in body' substring scan or a refusal
        # whenever the fence is unclosed rejects this valid declaration.
        body = GOOD_BODY + MERGED_DECL + GOOD_RECORD + "```\nunclosed aside\n"
        runner = merged_runner(merged_payload(body = body), behind = 2)
        assert self._gate(runner) == 0
        assert "body declares" in capsys.readouterr().out

    def test_a_declaration_with_an_indented_mention_passes(self, capsys):
        # MUT:merged-check-indented-reject -- an indented mention is not a
        # declaration; refusing because one appears rejects this valid declaration.
        body = GOOD_BODY + MERGED_DECL + "    merged-check: this is a template mention\n" + GOOD_RECORD
        runner = merged_runner(merged_payload(body = body), behind = 2)
        assert self._gate(runner) == 0
        assert "body declares" in capsys.readouterr().out

    def test_the_first_prose_declaration_is_used(self, capsys):
        # MUT:merged-check-last-entry-used -- taking the last declaration instead
        # of the first changes which compile is reported for this body.
        second = "merged-check: `npx vue-tsc --noEmit` on master@base+head\n"
        runner = merged_runner(merged_payload(body = GOOD_BODY + MERGED_DECL + second + GOOD_RECORD), behind = 4)
        assert self._gate(runner) == 0
        out = capsys.readouterr().out
        assert "cargo check --workspace --tests" in out, out
        assert "vue-tsc" not in out, out

    def test_a_current_base_needs_no_declaration(self, capsys):
        # MUT:merged-check-always-demand -- demanding the declaration even when
        # the base is level with master reddens this clean run.
        runner = merged_runner(merged_payload(body = GOOD_BODY + GOOD_RECORD), behind = 0)
        assert self._gate(runner) == 0
        out = capsys.readouterr().out
        assert "not behind" in out, out
        assert "behind_by=0" in out, out

    def test_an_api_failure_refuses_blind(self, capsys):
        # MUT:merged-check-api-skip -- treating a non-2xx compare as "no lag"
        # would turn a failing endpoint into a green gate.
        # MUT:merged-check-http-500-not-retryable -- dropping API_REFUSED from the
        # HTTP failure message blinds the caller's retry regex to this transient failure.
        runner = merged_runner(merged_payload(), behind = 1, compare_status = 500)
        assert self._gate(runner) == 1
        err = capsys.readouterr().err
        assert "merged-check-gate:" in err, err
        assert "API" in err, err
        assert "refusing blind" in err, err
        assert "API_REFUSED" in err, err
        assert re.search(r"transport failure|connection reset|timeout|TLS handshake|ImportError|API_REFUSED", err), err

    def test_a_404_not_found_names_the_base_flag(self, capsys):
        # MUT:merged-check-404-generic -- sending a 404 Not Found through the
        # generic API_REFUSED message hides that a missing compare branch is a
        # --base configuration error.
        runner = merged_runner(merged_payload(), behind = 1, compare_status = 404, error_message = "Not Found")
        assert self._gate(runner) == 1
        err = capsys.readouterr().err
        assert "404 Not Found" in err, err
        assert "does not exist" in err, err
        assert "check --base" in err, err

    def test_a_transport_failure_carries_the_retry_marker(self, capsys):
        # MUT:merged-check-api-skip -- dropping the transport text from the
        # refusal blinds the caller's retry regex to this transient failure.
        runner = merged_runner(merged_payload(), behind = 1, transport_error = True)
        assert self._gate(runner) == 1
        err = capsys.readouterr().err
        assert "merged-check-gate:" in err, err
        assert re.search(r"transport failure|connection reset|timeout|TLS handshake|ImportError", err), err

    @pytest.mark.parametrize("payload", [{}, {"status": "behind"}, {"behind_by": "3"}, {"behind_by": True}, {"behind_by": None}])
    def test_a_compare_answer_without_an_integer_behind_by_refuses_blind(self, capsys, payload):
        # MUT:merged-check-missing-field-zero -- defaulting a missing or non-int
        # behind_by to 0 silently disables the gate on a malformed API answer.
        runner = merged_runner(merged_payload(), behind = 1, compare_payload = payload)
        assert self._gate(runner) == 1
        err = capsys.readouterr().err
        assert "no integer behind_by" in err, err
        assert "refusing blind" in err, err

    def test_a_payload_without_a_base_sha_is_inert_not_red(self, capsys):
        # MUT:merged-check-empty-base-refused -- refusing an absent base.sha turns
        # fixture payloads red instead of loudly inert.
        pr = merged_payload()
        del pr["base"]["sha"]
        runner = merged_runner(pr, behind = 1)
        assert self._gate(runner) == 0
        out = capsys.readouterr().out
        assert "no base commit SHA" in out, out

    def test_the_break_glass_flag_skips_loudly(self, capsys):
        # MUT:merged-check-break-glass-silent -- dropping the printed skip line
        # makes an unrecorded break-glass a green line that certifies nothing.
        runner = merged_runner(merged_payload(body = GOOD_BODY + GOOD_RECORD), behind = 1)
        assert self._gate(runner, merged_check_gate = False) == 0
        assert "SKIPPED by --no-merged-check" in capsys.readouterr().out

    def test_a_signed_waiver_file_cannot_reach_it(self, tmp_path, capsys):
        # MUT:merged-check-waivable -- the waivable set of the signed file stays
        # c3 < 3: evidence of a compile is not an exception anyone can buy.
        alerts = tmp_path / "_alerts"
        alerts.mkdir(exist_ok = True)
        waiver = alerts / "pr-merge-waiver-r-1.md"
        waiver.write_text(_waiver_text(), encoding = "utf-8")
        runner = merged_runner(merged_payload(body = GOOD_BODY + GOOD_RECORD), behind = 1)
        assert self._gate(runner, waiver = waiver) == 1
        assert "merged-check-gate:" in capsys.readouterr().err

    def test_the_category_is_never_waivable(self, monkeypatch):
        # MUT:merged-check-waivable -- dropping the category clause in
        # split_waivable reddens this pair once the regex is widened.
        monkeypatch.setattr(pr_gate_module, "_WAIVABLE_C3_RE", re.compile(r"^(?:verify record c3=(?P<c3>\d+) < 3|merged-check-gate: )"))
        refusal = "merged-check-gate: the PR base is 1 commit(s) behind master and the body carries no 'merged-check:' entry — merge-tree clean is not compile evidence (L14688); compile the head merged onto current master and record it"
        blocking, waivable = pr_gate_module.split_waivable(["verify record c3=0 < 3", refusal])
        assert waivable == ["verify record c3=0 < 3"]
        assert blocking == [refusal]

class test_cli_accepts_the_merged_check_flag:
    def test_both_lanes_take_the_switch(self, monkeypatch):
        # MUT:merged-check-flag-unwired -- a parsed flag that never reaches
        # _gate reddens this wiring check.
        seen: dict = {}

        def fake_gate(repo, pr, expect_head, **kwargs):
            seen.update(kwargs)
            return 0

        monkeypatch.setattr(pr_gate_module, "_gate", fake_gate)

        for lane in ("check", "merge"):
            assert pr_gate_module.main([lane, "--repo", "o/r", "--pr", "1", "--expect-head", HEAD_SHA, "--no-merged-check"]) == 0
            assert seen["merged_check_gate"] is False
            assert seen["do_merge"] is (lane == "merge")

        assert pr_gate_module.main(["check", "--repo", "o/r", "--pr", "1", "--expect-head", HEAD_SHA]) == 0
        assert seen["merged_check_gate"] is True

    def test_the_switch_is_in_the_help_text(self, capsys):
        # MUT:merged-check-flag-unwired -- a break-glass flag a human cannot find
        # in --help is not a channel.
        with pytest.raises(SystemExit):
            pr_gate_module.main(["check", "--help"])

        assert "--no-merged-check" in capsys.readouterr().out
