"""The depspec-lint caller as a generator template (2026-12-26).

Before this, the 36 family repositories hand-wrote their depspec caller in
a dozen shapes. The generator now owns two canonical renderings —
``depspec`` (strict) and ``depspec-advisory`` (``strict: false``, a per-repo
product decision) — and the audit reads every hand-written shape the fleet
carries as a generator-owned ``stale`` rather than a hand-edit ``drifted``.

Pinned here:

* both canonical templates render byte-for-byte to the shapes the fleet
  already carries (the full form and the bare+``strict: false`` form), so
  regeneration is a no-op for a repo already on the canonical bytes;
* every legacy variant classifies as ``stale`` at its own ref rather than
  ``drifted``;
* the advisory gate renders an advisory caller and the strict gate a strict
  one — regeneration cannot flip a repository mode;
* ``render_caller`` resolves a bare ``with: devtools-ref:`` marker the same
  way it resolves the ``@`` marker.
"""

from __future__ import annotations

import pytest

from celestia_devtools.repo import init as init_mod
from celestia_devtools.repo.init import (
    LEGACY_TEMPLATE_VARIANTS,
    OPT_IN_GATES,
    PINNED_DEVTOOLS_REF,
    TEMPLATE_SOURCES,
    _T_DEPSPEC_LINT,
    _T_DEPSPEC_LINT_ADVISORY,
    _T_DEPSPEC_LINT_BARE,
    _T_DEPSPEC_LINT_PRE_VIS,
    _T_DEPSPEC_LINT_ADVISORY_PRE_VIS,
    caller_render_state,
    render_caller,
)

REF = PINNED_DEVTOOLS_REF


def test_both_gates_are_registered_on_the_shared_callee():
    assert OPT_IN_GATES["depspec"][0] == "depspec-lint.yml"
    assert OPT_IN_GATES["depspec-advisory"][0] == "depspec-lint.yml"
    assert TEMPLATE_SOURCES["depspec-lint.yml"] is _T_DEPSPEC_LINT


def test_strict_template_is_the_full_pinned_form():
    rendered = render_caller(_T_DEPSPEC_LINT, REF)
    assert "uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@" + REF in rendered
    assert f"devtools-ref: {REF}" in rendered
    assert "runner: ${{ vars.LINT_RUNNER" in rendered
    assert "lane: ${{ vars.LINT_LANE" in rendered
    assert "strict" not in rendered


def test_master_render_drops_the_devtools_ref_input_but_keeps_the_lane():
    rendered = render_caller(_T_DEPSPEC_LINT, "master")
    assert "@master" in rendered
    assert "devtools-ref" not in rendered
    assert "runner: ${{ vars.LINT_RUNNER" in rendered


def test_advisory_template_differs_from_strict_by_exactly_strict_false():
    strict = render_caller(_T_DEPSPEC_LINT, REF)
    advisory = render_caller(_T_DEPSPEC_LINT_ADVISORY, REF)
    assert advisory == strict.replace(
        "      lane: ",
        "      strict: false" + chr(10) + "      lane: ",
        1,
    )
    # Both layers stay pinned; only the mode differs.
    assert f"devtools-ref: {REF}" in advisory
    assert "strict: false" not in strict


def test_every_legacy_variant_classifies_as_stale_not_drifted():
    for legacy in LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT]:
        text = render_caller(legacy, REF)
        state, ref = caller_render_state(text, _T_DEPSPEC_LINT)
        assert state == "stale", (state, legacy[:40])
        assert ref == REF


def test_canonical_renders_classify_as_clean():
    assert caller_render_state(render_caller(_T_DEPSPEC_LINT, REF), _T_DEPSPEC_LINT)[0] == "clean"
    # The bare shape is a registered legacy: against the strict template it
    # reads as generator-owned stale — not clean, not drifted.
    assert caller_render_state(render_caller(_T_DEPSPEC_LINT_BARE, REF), _T_DEPSPEC_LINT)[0] == "stale"


def test_siblings_are_symmetric():
    strict_text = render_caller(_T_DEPSPEC_LINT, REF)
    assert caller_render_state(strict_text, _T_DEPSPEC_LINT_ADVISORY)[0] == "clean"


def test_advisory_is_not_a_legacy_of_the_strict_gate():
    # Regenerating with --gate depspec must not be told an advisory repo is
    # 'stale, regenerate' — that would flip it to strict. The advisory shape
    # classifies against its OWN template only.
    advisory_text = render_caller(_T_DEPSPEC_LINT_ADVISORY, REF)
    assert caller_render_state(advisory_text, _T_DEPSPEC_LINT_ADVISORY)[0] == "clean"
    # Against the strict template the advisory shape is a SIBLING canonical
    # rendering (ALT_TEMPLATE_VARIANTS): in place, so `--check` does not redden
    # an advisory repo and `--gate depspec` does not tell it to flip to strict.
    # MUT:drop-alt-entry (remove the strict->advisory ALT entry) reds this.
    assert caller_render_state(advisory_text, _T_DEPSPEC_LINT)[0] == "clean"


def test_bare_with_ref_marker_renders_like_the_at_marker():
    # The legacy variants carry `devtools-ref: __DEVTOOLS_REF__` inside a
    # `with:` block; render_caller must resolve it to the same ref.
    rlr = [v for v in LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT] if "runner:" in v and "strict" not in v][0]
    rendered = render_caller(rlr, REF)
    assert f"devtools-ref: {REF}" in rendered
    assert "__DEVTOOLS_REF__" not in rendered


def test_each_gate_writes_its_own_bytes(tmp_path):
    # MUT:gate-template-source — if _ensure_workflows rendered from the shared
    # filename's default instead of the gate's template, --gate depspec-advisory
    # would write the strict bytes under an advisory label (the review catch).
    for gate, template, marker in (
        ("depspec", _T_DEPSPEC_LINT, "strict: false"),
        ("depspec-advisory", _T_DEPSPEC_LINT_ADVISORY, "strict: false"),
    ):
        root = tmp_path / gate
        (root / ".github" / "workflows").mkdir(parents=True)
        init_mod._ensure_workflows(root, force=True, gates=(gate,))
        written = (root / ".github" / "workflows" / "depspec-lint.yml").read_text(encoding="utf-8")
        assert written == render_caller(template, REF), gate
        assert (marker in written) == (gate == "depspec-advisory"), gate


def test_legacy_match_ignores_trailing_whitespace():
    # Three fleet files (ayane, kotama, malkuth) differ from their shape only
    # by EOF whitespace; that is not a hand edit.
    legacy = LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT][0]
    text = render_caller(legacy, REF) + "\n\n"
    assert caller_render_state(text, _T_DEPSPEC_LINT)[0] == "stale"


def test_a_stale_caller_is_reported_once_with_the_strict_gate(tmp_path):
    # Both warning channels report a stale opt-in caller (pre-existing fleet
    # behaviour, same for verify-versions); what must NOT happen is two DIFFERENT
    # gate hints for one file, or an advisory hint on a strict file.
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "depspec-lint.yml").write_text(render_caller(_T_DEPSPEC_LINT_BARE, REF[:-4] + "0000"), encoding="utf-8")
    hints = {w for w in init_mod.opt_in_drift_warnings(workflows) if "depspec" in w}
    assert all("--gate depspec --force" in w for w in hints), hints
    assert not any("depspec-advisory" in w for w in hints), hints


def test_an_advisory_shaped_caller_is_hinted_to_the_advisory_gate(tmp_path):
    # Following the strict hint would write the strict bytes and let the
    # carry-over re-append `strict: false` AFTER `lane:` — a drifted shape that
    # cannot converge. The hint has to name the gate that reaches clean.
    # MUT:hint-primary-gate (always hint names[0]) reds this.
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    bare_advisory = [v for v in LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT] if "strict: false" in v and "runner" not in v][0]
    (workflows / "depspec-lint.yml").write_text(render_caller(bare_advisory, REF[:-4] + "0000"), encoding="utf-8")
    hints = {w for w in init_mod.opt_in_drift_warnings(workflows) if "depspec" in w}
    assert all("--gate depspec-advisory --force" in w for w in hints), hints
    unpinned = {w for w in init_mod.unpinned_caller_warnings(workflows) if "depspec" in w}
    assert all("--gate depspec-advisory --force" in w for w in unpinned), unpinned


def test_following_the_hint_converges_to_clean(tmp_path):
    # MUT:hint-gate — end to end: the hinted command must leave the file clean.
    root = tmp_path / "repo"
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    bare_advisory = [v for v in LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT] if "strict: false" in v and "runner" not in v][0]
    (workflows / "depspec-lint.yml").write_text(render_caller(bare_advisory, REF[:-4] + "0000"), encoding="utf-8")
    hint = [w for w in init_mod.opt_in_drift_warnings(workflows) if "depspec" in w][0]
    assert "depspec-advisory" in hint
    init_mod._ensure_workflows(root, force=True, gates=("depspec-advisory",))
    after = (workflows / "depspec-lint.yml").read_text(encoding="utf-8")
    assert caller_render_state(after, _T_DEPSPEC_LINT_ADVISORY)[0] == "clean"


@pytest.mark.parametrize(
    "template",
    [_T_DEPSPEC_LINT, _T_DEPSPEC_LINT_ADVISORY],
)
def test_a_canonical_caller_at_a_non_current_ref_is_still_reported(template):
    # MUT:sibling-clean-at-any-ref — the sibling branch once returned clean for
    # ANY ref, and the audit keeps the best state across the gates owning a file,
    # so that clean outranked the strict gate's stale for arona (canonical strict
    # at an older pin) — it went silent until the mutation lane measured it.
    text = render_caller(template, REF[:-4] + "0000")
    assert caller_render_state(text, _T_DEPSPEC_LINT)[0] == "stale"
    assert caller_render_state(text, _T_DEPSPEC_LINT_ADVISORY)[0] == "stale"
    floating = render_caller(template, "master")
    assert caller_render_state(floating, _T_DEPSPEC_LINT)[0] == "master"
    assert caller_render_state(floating, _T_DEPSPEC_LINT_ADVISORY)[0] == "master"
    current = render_caller(template, REF)
    assert caller_render_state(current, _T_DEPSPEC_LINT)[0] == "clean"
    assert caller_render_state(current, _T_DEPSPEC_LINT_ADVISORY)[0] == "clean"


def test_a_stale_canonical_strict_caller_is_warned_and_hinted_to_its_gate(tmp_path):
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "depspec-lint.yml").write_text(render_caller(_T_DEPSPEC_LINT, REF[:-4] + "0000"), encoding="utf-8")
    hints = {w for w in init_mod.opt_in_drift_warnings(workflows) if "depspec" in w}
    assert hints and all("--gate depspec --force" in w for w in hints), hints
    assert init_mod.unpinned_caller_warnings(workflows)


def test_the_legacy_registry_keeps_every_fleet_shape():
    # MUT:drop-a-legacy-shape — removing one entry would push that shape's
    # repositories (19 for RLR) from stale into drifted with no test red.
    shapes = LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT]
    rendered = [render_caller(s, REF) for s in shapes]
    assert any("runner:" in r and "strict" not in r for r in rendered), "RLR (19 repos)"
    assert any("  check:" in r and "with:" not in r for r in rendered), "OLDJOB (the old-job family, 5 repos incl. the ±ref variants)"
    assert any("name: depspec-Lint" in r for r in rendered), "OLDJOB_LOWER (himari)"
    assert any("  check:" in r and "devtools-ref" in r for r in rendered), "OLDJOB_REF (0721)"
    assert any("      - main" in r for r in rendered), "MAIN (github.io)"
    assert any("strict: false" in r and "runner" not in r for r in rendered), "BARE_ADVISORY (plana)"
    assert any("strict: false" in r and "runner" in r for r in rendered), "WOWSP"
    assert len(shapes) == 10  # BARE, RLR, OLDJOB, OLDJOB_LOWER, OLDJOB_REF, PRE_VIS, ADVISORY_PRE_VIS, MAIN, BARE_ADVISORY, WOWSP


def test_the_canonical_renders_are_pinned_by_hash():
    # MUT:swap-runner-lane — reordering the with-block (or any byte of the two
    # canonical templates) changes what every regenerated repository carries, so
    # the rendered bytes at the current pin are pinned. Changing a template on
    # purpose means updating this hash in the same PR and saying why.
    import hashlib
    expected = {
        "strict": "9b4b35273ce250c9d953ab6a19eef734650e406b82d77004b3ad888de6568d96",
        "advisory": "7de9274801d02732b435000de5e5c76df54ef011f2a10620daf576385d8140bc",
    }
    for name, template in (("strict", _T_DEPSPEC_LINT), ("advisory", _T_DEPSPEC_LINT_ADVISORY)):
        digest = hashlib.sha256(render_caller(template, REF).encode("utf-8")).hexdigest()
        assert digest == expected[name], (name, digest)


def test_the_pre_visibility_canonical_bytes_read_as_stale_not_drifted():
    # MUT:drop-pre-vis-legacy — the first regeneration wave was in flight when the
    # comment became visibility-neutral, so seven open PRs carry these bytes. They
    # must read generator-owned `stale` (advance by regenerating), not `drifted`
    # (a hand-edit accusation the PR bodies would then have to answer).
    old = render_caller(_T_DEPSPEC_LINT_PRE_VIS, REF)
    # Pin the BYTES, not just the verdict: a self-consistent fabricated variant
    # would satisfy every other assertion while the seven open PRs (which carry
    # the real superseded render) still classified drifted.
    import hashlib
    assert hashlib.sha256(old.encode()).hexdigest() == "05f255257af8ef6615437e62e799275b041516ec0ef13018778708a1d262511c"
    # The advisory twin too: the wave had no advisory PR, but the same template
    # edit changed that render, so those bytes must advance, not accuse. Both
    # hash pins are what make a fabricated registration red: the mechanism test
    # alone passes on any self-consistent variant, which is measured below.
    # MUT:fabricated-pre-vis-hash (edit either literal) reddens this test.
    adv_old = render_caller(_T_DEPSPEC_LINT_ADVISORY_PRE_VIS, REF)
    assert hashlib.sha256(adv_old.encode()).hexdigest() == "e0cabbaba07fa1f32856afffdb3b96e6122281069446d0e1d840a91a491cde5e"
    assert caller_render_state(adv_old, _T_DEPSPEC_LINT_ADVISORY)[0] == "stale"
    assert _T_DEPSPEC_LINT_ADVISORY_PRE_VIS in LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT_ADVISORY]
    assert old != render_caller(_T_DEPSPEC_LINT, REF)
    assert caller_render_state(old, _T_DEPSPEC_LINT)[0] == "stale"
    assert _T_DEPSPEC_LINT_PRE_VIS in LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT]
