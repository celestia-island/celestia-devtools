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
import pathlib
import tempfile
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

def test_lint_callees_cap_their_job_runtime():
    for filename, job in (("commit-msg-lint.yml", "lint"), ("pr-title-check.yml", "title")):
        document = yaml.safe_load((WORKFLOWS / filename).read_text(encoding = "utf-8"))
        assert document["jobs"][job]["timeout-minutes"] == 60, filename

def test_lint_callees_keep_the_lane_fallback():
    # ci-cache.yml joined this pin on 2026-12-30 (farm governance): its job
    # hardcoded `ubuntu-latest`, so private-org callers hit the Actions-budget
    # refusal on every master push. The expression is pinned verbatim AND as
    # parsed YAML, so either spelling drift or a declaration drift reds this.
    # MUT: M-CACHE-LANE-REVERT -- restoring `runs-on: ubuntu-latest` reds the
    # ci-cache assertion below.
    expression = """${{ fromJSON(inputs.runner || vars.LINT_RUNNER || '["ubuntu-latest"]') }}"""
    callees = (("commit-msg-lint.yml", "lint"), ("pr-title-check.yml", "title"), ("depspec-lint.yml", "depspec"), ("ci-cache.yml", "cache"))

    for filename, job in callees:
        text = (WORKFLOWS / filename).read_text(encoding = "utf-8")
        assert """vars.LINT_RUNNER || '["ubuntu-latest"]'""" in text, filename
        assert expression in text, filename
        assert yaml.safe_load(text)["jobs"][job]["runs-on"] == expression, filename

    # The empty default is what lets a caller that passes no runner input still
    # resolve the calling repository's LINT_RUNNER variable.
    document = yaml.safe_load((WORKFLOWS / "ci-cache.yml").read_text(encoding = "utf-8"))
    runner_input = document[True]["workflow_call"]["inputs"]["runner"]
    assert runner_input["type"] == "string"
    assert runner_input["required"] is False
    assert runner_input["default"] == ""

def test_ci_cache_self_hosted_arm_does_not_depend_on_setup_python():
    # S1: the farm is Debian 12, where actions/setup-python deterministically
    # fails. The hosted lane keeps setup-python and its Python 3.11 baseline,
    # while the self-hosted lane must take preinstalled python3 plus the
    # Ensure celestia-devtools fallback chain that depspec-lint already proves.
    # MUT: M-SETUP-PYTHON-UNCONDITIONAL -- dropping the setup-python step's if
    # reds this assertion (the runner.environment gate is the contract).
    document = yaml.safe_load((WORKFLOWS / "ci-cache.yml").read_text(encoding = "utf-8"))
    steps = document["jobs"]["cache"]["steps"]
    setup_python = [step for step in steps if str(step.get("uses", "")).startswith("actions/setup-python@")]
    assert len(setup_python) == 1
    condition = str(setup_python[0].get("if", ""))
    assert "runner.environment" in condition
    assert "github-hosted" in condition
    assert setup_python[0]["with"]["python-version"] == "3.11"

    ensure = [step for step in steps if step.get("name") == "Ensure celestia-devtools"]
    assert len(ensure) == 1
    script = str(ensure[0]["run"])
    assert 'grep -qw ci-cache <<<"$DT_HELP"' in script
    assert "PIP_BIN install --user --force-reinstall --break-system-packages" in script
    assert "git+https://github.com/celestia-island/celestia-devtools.git@${DEVTOOLS_REF:-master}" in script
    assert "git clone --depth 1 --branch" in script
    # cache_policy parses YAML with PyYAML; the pure-stdlib clone arm must
    # verify it and fail loudly, never let the audit die later unprepared.
    # MUT: M-CACHE-PYYAML-GUARD -- dropping the yaml import check reds below.
    assert "import celestia_devtools.ci.cache_policy, yaml" in script
    assert "PyYAML missing" in script

    audit = [step for step in steps if step.get("name") == "Audit cache steps"]
    assert len(audit) == 1
    assert "$DT_CMD ci-cache" in str(audit[0]["run"])
    assert "python -m celestia_devtools.ci.cache_policy" not in str(audit[0]["run"])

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

    guards = [step for step in steps if step.get("name") == "Validate the toolchain input"]
    assert len(guards) == 1, filename
    assert guards[0]["env"]["SEMVER_TOOLCHAIN"] == "${{ inputs.toolchain }}", filename
    assert steps.index(guards[0]) < steps.index(installs[0]), filename

    # `rustup default` loses to a rust-toolchain.toml in the checkout, so the
    # pin is re-applied as a directory override after the install and before
    # the cache step reads the environment. RUSTUP_TOOLCHAIN is refused by the
    # test because rust-cache hashes every RUST* variable into its key.
    # MUT: M-PIN-STEP -- deleting the step reds this; M-PIN-ENV -- moving the
    # value into the script text reds the `run:` scan; M-PIN-ORDER -- moving
    # it after rust-cache reds the ordering.
    pins = [step for step in steps if step.get("name") == "Pin the toolchain inside the checkout"]
    assert len(pins) == 1, filename
    assert pins[0]["env"]["SEMVER_TOOLCHAIN"] == "${{ inputs.toolchain }}", filename
    assert 'rustup override set --path "$GITHUB_WORKSPACE" "$SEMVER_TOOLCHAIN"' in pins[0]["run"], filename
    # ... and nothing exports it to the job (no RUST* env key, no GITHUB_ENV).
    assert all(not any(str(key).startswith("RUST") for key in step.get("env", {})) for step in steps), filename
    assert all("GITHUB_ENV" not in step.get("run", "") for step in steps), filename
    caches = [step for step in steps if step.get("uses") == "Swatinem/rust-cache@v2"]
    assert len(caches) == 1, filename
    assert steps.index(installs[0]) < steps.index(pins[0]) < steps.index(caches[0]), filename
    # The override outlives the job on a persistent runner; it is dropped on
    # every exit path, after the diff step.
    drops = [step for step in steps if step.get("name") == "Drop the checkout's toolchain override"]
    assert (len(drops) == 1) and (steps[-1] is drops[0]), filename
    assert drops[0]["if"] == "always()", filename
    assert 'rustup override unset --path "$GITHUB_WORKSPACE"' in drops[0]["run"], filename

    # The whitelist is the one in the file, run by the shell that will run it.
    declared = re.search(r"^\s*re='(.+)'\s*$", text, re.MULTILINE)
    assert declared, filename
    pattern = declared.group(1)
    accepted = ("stable", "beta", "nightly", "nightly-2026-05-01", "1.100.1", "1.101.0", "1.100.1-alpha.1")

    for value in accepted:
        assert _bash_matches(pattern, value), value

    # Two-component `1.NN` floats: the action rewrites it to a date-derived
    # version. Channel arithmetic floats the same way. The rest are malformed
    # (`.` / `1..1` / `1.100.` keep every `[0-9]+` on its leash: loosened to
    # `[0-9]*` they pass and reach rustup), a typo, a prefix, a dangling
    # prerelease separator, or shell/workflow-command syntax.
    rejected = ("", "1.100", "1.101", "v1.100.1", "latest", "1.100.1 ", " nightly", "stable minus 2 releases", "stable 2 weeks ago", "nightly-latest", "1.100.1; echo pwned", "1.100.1\n::warning::pwned", "$(whoami)", "1.100.1/targets", ".", "1..1", "1.100.", "1.100.1-")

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

def _run_scripts(document):
    # Every `run:` scalar in a workflow file, as (path, script).
    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                if (key == "run") and isinstance(value, str):
                    yield path + ".run", value
                else:
                    yield from walk(value, path + "." + str(key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from walk(value, f"{path}[{index}]")

    yield from walk(document, "")

def test_workflow_run_comments_do_not_contain_template_expressions():
    # GitHub parses `${{ }}` over the whole `run:` string, comments
    # included: an empty pair of braces in a comment is an expression with
    # nothing in it, and the reusable workflow then fails to parse at
    # dispatch time -- every caller of semver-checks.yml got HTTP 422
    # "(Line: 97, Col: 14): An expression was expected" on 2026-12-28 from
    # one such comment. A real expression on a code line is fine; the scan
    # is for comment lines only.
    # MUT: M-RUN-COMMENT-EXPR -- putting a template expression back into a
    # comment inside a run script reds this by file and line.
    offenders = []

    for path in sorted(WORKFLOWS.glob("*.yml")):
        document = yaml.safe_load(path.read_text(encoding = "utf-8"))

        for where, script in _run_scripts(document):
            for number, line in enumerate(script.splitlines(), 1):
                if line.lstrip().startswith("#") and ("${{" in line):
                    offenders.append(f"{path.name}{where}:{number}: {line.strip()}")

    assert not offenders, "GitHub parses `${{` inside run comments: " + " | ".join(offenders)

def _stub_toolchain(tmp, recorder, rustup_body):
    # No Rust on the host that runs this suite: rustup / rustc / cargo / rustdoc
    # are shell stubs, and the rustup one records its argv.
    binaries = tmp / "bin"
    binaries.mkdir(exist_ok = True)

    def write(name, body):
        path = binaries / name
        path.write_text("#!/bin/sh\n" + body, encoding = "utf-8")
        path.chmod(0o755)

    write("rustup", f'printf "%s\\n" "$@" >> {recorder}\n{rustup_body}')

    for name in ("rustc", "cargo", "rustdoc"):
        write(name, f'echo "{name} 1.100.1 (stub)"\n')

    return binaries

def test_semver_toolchain_pin_and_drop_steps_run_rustup_override_as_written():
    # The wiring above is text; this runs the two steps' own scripts against
    # stub binaries (the suite's host has no Rust). The override must target
    # the workspace -- never the cwd the step happens to start in -- must
    # carry the validated input, must stop the step when rustup fails, and
    # the drop step must unset the same path.
    # MUT: M-PIN-PATH -- `--path "$PWD"` instead of the workspace reds this;
    # MUT: M-DROP-PATH -- `unset "$PWD"` reds this (both rows in the PR body).
    text = (WORKFLOWS / "semver-checks.yml").read_text(encoding = "utf-8")
    document = yaml.safe_load(text)
    steps = document["jobs"]["semver"]["steps"]
    pin = next(step for step in steps if step.get("name") == "Pin the toolchain inside the checkout")
    drop = next(step for step in steps if step.get("name") == "Drop the checkout's toolchain override")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix = "semver-pin-"))
    workspace = tmp / "checkout"
    (workspace / "packages" / "deep").mkdir(parents = True)
    recorder = tmp / "rustup-argv"
    binaries = _stub_toolchain(tmp, recorder, 'echo "stub rustup $2"\n')
    env = {"PATH": f"{binaries}:/usr/bin:/bin", "GITHUB_WORKSPACE": str(workspace), "SEMVER_TOOLCHAIN": "1.100.1", "HOME": str(tmp)}

    # Launched from a subdirectory, as a `run:` step nested under the
    # checkout would be: the override path must still be the workspace.
    pinned = subprocess.run(["/bin/bash", "-c", pin["run"]], env = env, cwd = workspace / "packages" / "deep", capture_output = True, text = True)
    assert pinned.returncode == 0, pinned.stderr
    assert pinned.stdout.endswith("rustdoc 1.100.1 (stub)\n"), pinned.stdout
    assert recorder.read_text(encoding = "utf-8").splitlines() == ["override", "set", "--path", str(workspace), "1.100.1"]
    assert 'rustup override set --path "$GITHUB_WORKSPACE"' in pin["run"]

    recorder.unlink()
    dropped = subprocess.run(["/bin/bash", "-c", drop["run"]], env = env, capture_output = True, text = True)
    assert dropped.returncode == 0, dropped.stderr
    assert recorder.read_text(encoding = "utf-8").splitlines() == ["override", "unset", "--path", str(workspace)]

    # Fail closed: a rustup that cannot set the override fails the step before
    # the version lines print.
    recorder.unlink()
    _stub_toolchain(tmp, recorder, 'echo "stub rustup failure" >&2\nexit 3\n')
    failed = subprocess.run(["/bin/bash", "-c", pin["run"]], env = env, capture_output = True, text = True)
    assert (failed.returncode == 3) and (failed.stdout == ""), failed
