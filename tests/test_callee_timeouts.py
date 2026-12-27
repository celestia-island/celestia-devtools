"""The reusable lint callees must cap their job runtime (SR-16 follow-up).

Caller jobs cannot set `timeout-minutes` (AGENTS [[ci]]), so the bound has to
live in the callee. Without it, a caller that pins the self-hosted farm through
`runner` runs with no upper bound at all — fuuka's pr-title-check did exactly
that.
"""

from __future__ import annotations
from pathlib import Path
import re
import subprocess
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

def _bash_matches(pattern, value):
    # The same shell and the same `=~` form the workflow step uses: the
    # pattern arrives as an argument, so it is a regex, not a literal.
    command = ["bash", "-c", '[[ "$1" =~ $2 ]]', "bash", value, pattern]
    return subprocess.run(command, capture_output = True).returncode == 0

def test_semver_callee_pins_its_toolchain_through_a_validated_input():
    # rust-cache keys on the rust environment. A rustc upgrade changes the
    # restore key, and a cold run that never finishes never saves a cache
    # (plana 2026-12: 1.100.1 -> 1.101.0 left a 2.3 GB warm cache unreachable
    # behind a new key). So the callee takes an exact `toolchain` the caller
    # can pin. The value must reach the action through `with:` only, and the
    # whitelist step must read it from `env` -- a `${{ }}` inside `run:`
    # would be shell injection.
    # MUT: M-TOOLCHAIN-WITH -- dropping the `with:` block reds the wiring
    # assertions; MUT: M-TOOLCHAIN-ENV -- moving the env value into the script
    # text reds the `run:` scan; MUT: M-TOOLCHAIN-REGEX -- loosening the
    # whitelist to `.*` reds the reject list.
    filename = "semver-checks.yml"
    text = (WORKFLOWS / filename).read_text(encoding = "utf-8")
    document = yaml.safe_load(text)
    inputs = document[True]["workflow_call"]["inputs"]  # bare `on:` parses as True
    assert inputs["toolchain"]["type"] == "string", filename
    assert inputs["toolchain"]["default"] == "stable", filename
    assert inputs["toolchain"]["required"] is False, filename

    steps = document["jobs"]["semver"]["steps"]
    installs = [step for step in steps if str(step.get("uses", "")).startswith("dtolnay/rust-toolchain@")]
    assert len(installs) == 1, filename
    # The ref stays `@stable`, whose action.yml declares `toolchain` with
    # `default: stable`: a caller that omits the input hands the action the
    # same value it resolved before the input existed.
    assert installs[0]["uses"] == "dtolnay/rust-toolchain@stable", filename
    assert installs[0]["with"]["toolchain"] == "${{ inputs.toolchain }}", filename
    assert all("${{ inputs.toolchain" not in step.get("run", "") for step in steps), filename

    guards = [step for step in steps if "SEMVER_TOOLCHAIN" in step.get("env", {})]
    assert len(guards) == 1, filename
    assert guards[0]["env"]["SEMVER_TOOLCHAIN"] == "${{ inputs.toolchain }}", filename
    assert steps.index(guards[0]) < steps.index(installs[0]), filename

    # The whitelist is the one in the file, run by the shell that will run it.
    declared = re.search(r"^\s*re='(.+)'\s*$", text, re.MULTILINE)
    assert declared, filename
    pattern = declared.group(1)
    accepted = ("stable", "beta", "nightly", "nightly-2026-05-01", "1.100.1", "1.101.0")

    for value in accepted:
        assert _bash_matches(pattern, value), value

    # Two-component `1.NN` floats: the action rewrites it to a date-derived
    # version. Channel arithmetic floats the same way. Everything else here is
    # a typo, a prefix, or shell/workflow-command syntax.
    rejected = ("", "1.100", "1.101", "v1.100.1", "latest", "1.100.1 ", " nightly", "stable minus 2 releases", "stable 2 weeks ago", "nightly-latest", "1.100.1; echo pwned", "1.100.1\n::warning::pwned", "$(whoami)", "1.100.1/targets")

    for value in rejected:
        assert not _bash_matches(pattern, value), value

def test_semver_toolchain_whitelist_step_fails_closed_as_written():
    # The wiring above is text; this runs the step's own script. A rejected
    # value must exit non-zero with a workflow error that carries no raw
    # newline (a newline in a `::error::` line is a forged workflow command).
    document = yaml.safe_load((WORKFLOWS / "semver-checks.yml").read_text(encoding = "utf-8"))
    guard = next(step for step in document["jobs"]["semver"]["steps"] if "SEMVER_TOOLCHAIN" in step.get("env", {}))

    def run(value):
        return subprocess.run(["bash", "-c", guard["run"]], env = {"SEMVER_TOOLCHAIN": value, "PATH": "/usr/bin:/bin"}, capture_output = True, text = True)

    assert run("1.100.1").returncode == 0
    forged = run("1.100.1\n::warning::forged")
    assert forged.returncode == 1
    assert (forged.stdout.count("\n") == 1) and forged.stdout.startswith("::error::semver gate: toolchain '1.100.1::warning::forged'")
