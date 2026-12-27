"""The reusable lint callees must cap their job runtime (SR-16 follow-up).

Caller jobs cannot set `timeout-minutes` (AGENTS [[ci]]), so the bound has to
live in the callee. Without it, a caller that pins the self-hosted farm through
`runner` runs with no upper bound at all — fuuka's pr-title-check did exactly
that.
"""

from __future__ import annotations
from pathlib import Path
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

def test_lint_callees_cap_their_job_runtime():
    for filename, job in (("commit-msg-lint.yml", "lint"), ("pr-title-check.yml", "title")):
        document = yaml.safe_load((WORKFLOWS / filename).read_text(encoding = "utf-8"))
        assert document["jobs"][job]["timeout-minutes"] == 60, filename

def test_lint_callees_keep_the_lane_fallback():
    for filename in ("commit-msg-lint.yml", "pr-title-check.yml"):
        text = (WORKFLOWS / filename).read_text(encoding = "utf-8")
        assert "vars.LINT_RUNNER || '[\"ubuntu-latest\"]'" in text, filename

def test_semver_callee_reads_its_timeout_from_the_input():
    # The semver gate is the one callee whose runtime a caller may raise: a
    # baseline graph of ~1000 crates (plana) outlives the 60-minute literal.
    # The expression is pinned AS TEXT — a revert to the literal parses to the
    # same YAML scalar and no audit reads the job line (the mut lane proved
    # every other gate blind). MUT: M-REVERT — restoring `timeout-minutes: 60`
    # reds the text assertion; MUT: M-DEFAULT — `default: 0` reds the default.
    filename = "semver-checks.yml"
    text = (WORKFLOWS / filename).read_text(encoding = "utf-8")
    assert "timeout-minutes: ${{ inputs.timeout-minutes || 60 }}" in text, filename
    # PyYAML reads the bare `on:` key as the boolean True.
    inputs = yaml.safe_load(text)[True]["workflow_call"]["inputs"]
    assert inputs["timeout-minutes"]["type"] == "number", filename
    assert inputs["timeout-minutes"]["default"] == 60, filename
    assert inputs["timeout-minutes"]["required"] is False, filename


def test_semver_callee_declares_only_crates_with_a_typo_guard():
    # A caller that splits the gate per crate (to stay under the hosted
    # runner's cut-off) narrows the loop with `only-crates`. A name that
    # matches no member must fail the job — a typo here would skip the gate
    # for the crate it meant. MUT: M-ONLY-CRATES-TYPO-GUARD — deleting the
    # `named_seen` emptiness check reds this.
    text = (WORKFLOWS / "semver-checks.yml").read_text(encoding="utf-8")
    assert "ONLY_CRATES: ${{ inputs.only-crates }}" in text
    # PER NAME, not all-or-nothing: a typo in one of several names must refuse
    # too (the first cut let `a,bogus` exit 0 after diffing only `a`).
    assert 'NAMED["$crate"]=1' in text
    assert "only-crates names matched no diffed member" in text
    assert "${_miss[*]}" in text
