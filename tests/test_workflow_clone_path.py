"""Pin per-job isolation of the reusable gate workflows' devtools clones.

*Why this file exists:* the farm runs two runner slots per host (node-ci-4a /
node-ci-4b) and the slots share ``/tmp``. Four reusable gates cloned
celestia-devtools into fixed ``/tmp`` paths (``/tmp/celestia-devtools`` in
release-audit / verify-versions / type-escapes, ``/tmp/celestia-devtools-fv``
in family-versions), so two concurrent jobs fetched into the same ``.git`` and
one died on

    fatal: Unable to create '/tmp/celestia-devtools/.git/shallow.lock': File exists.

(hikari run 50607468776, npm lane). Every clone now lives under the runner
slot's own temp directory, ``RUNNER_TEMP``, and a missing ``RUNNER_TEMP`` stops
the lane loudly instead of falling back to the shared path.

The tests execute each workflow's real clone-step shell script with stubbed
``git`` / ``python3`` / ``rm`` on PATH and read the clone path out of the
recorded commands, so the fact they pin is which directory the clone uses,
not the spelling of the script.

*Seam-pin mutations this file kills* (each re-runnable against the tree):

| mutation | verdict |
| --- | --- |
| MUT:shared-clone-path - put a clone back on its fixed /tmp path; test_clone_path_is_per_job_unique reds | 1 red |
| MUT:stale-run-cwd - run the CLI from RUNNER_TEMP instead of the clone; test_clone_path_is_per_job_unique reds | 1 red |
| MUT:stale-rm-path - clean the shared /tmp path instead of the clone; test_clone_path_is_per_job_unique reds | 1 red |
| MUT:deep-clone-fetch - drop --depth 1 from the SHA fetch lane; test_clone_stays_shallow reds | 1 red |
| MUT:deep-clone-branch - drop --depth 1 from the branch clone lane; test_clone_stays_shallow reds | 1 red |
| MUT:tmp-fallback - fall back to /tmp when RUNNER_TEMP is unset; test_clone_path_fails_closed_without_runner_temp reds | 1 red |
"""
from __future__ import annotations
import os
import stat
import subprocess
from pathlib import Path
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
#: workflow file -> the step whose run script routes the CLI choice and clones.
ROUTING_STEPS = {"family-versions.yml": "Family versions", "release-audit.yml": "Release audit", "type-escapes.yml": "Scan for type escape hatches", "verify-versions.yml": "Verify versions"}
SHA = "0123456789abcdef0123456789abcdef01234567"
BRANCH = "v2026.11"

def _script(filename: str) -> str:
    doc = yaml.safe_load((WORKFLOW_DIR / filename).read_text(encoding = "utf-8"))
    steps = next(iter(doc["jobs"].values()))["steps"]

    for step in steps:
        if step.get("name") == ROUTING_STEPS[filename]:
            return str(step["run"])

    raise AssertionError(f"{filename} lost its {ROUTING_STEPS[filename]!r} step")

def _write_stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding = "utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

def _run(tmp_path: Path, runner_temp: Path | None, filename: str, ref: str) -> tuple[int, list[str]]:
    """Execute the clone step with stubs; return (rc, stdout lines).

    The stubs record what the script asks for. ``git init`` / ``git clone``
    create their target so the script's closing ``cd`` reaches the python3
    stub; the guard here keeps a regression to a fixed shared path from
    writing outside the test's directory. With ``runner_temp=None`` the
    ``RUNNER_TEMP`` variable is absent from the environment.
    """
    stubs = tmp_path / "stubs"
    stubs.mkdir(parents = True)
    _write_stub(stubs, "celestia-devtools", 'if [ "$1" = "--help" ]; then echo "family-versions package-rules release-audit type-escapes verify-versions"; else echo "STUB-PREINSTALLED-USED $*"; fi')
    _write_stub(stubs, "git", 'echo "STUB-GIT $*"\nif [ "$1" = "init" ] || [ "$1" = "clone" ]; then\n  for last; do :; done\n  case "$last" in "${RUNNER_TEMP:-/no-runner-temp}"/*) mkdir -p "$last" ;; esac\nfi\nif [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then echo "0123456789abcdef0123456789abcdef01234567"; fi\nexit 0')
    _write_stub(stubs, "rm", 'echo "STUB-RM $*"\nexit 0')
    _write_stub(stubs, "python3", 'echo "STUB-PYTHON3 cwd=$PWD $*"\nexit 0')
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents = True)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "GITHUB_WORKSPACE": str(workspace), "DEVTOOLS_REF": ref, "NPM_PACKAGE": "@celestia-island/hikari", "CRATES": "", "TAG_PREFIX": "v", "CRATE_TAG_PREFIX": "cargo-v", "IGNORE_BELOW": "", "SCAN_PATHS": "", "FAIL_ON_DTS": "", "BASELINE": "", "STRICT": ""}

    if runner_temp is None:
        env.pop("RUNNER_TEMP", None)
    else:
        env["RUNNER_TEMP"] = str(runner_temp)
        runner_temp.mkdir(parents = True)

    proc = subprocess.run(["bash", "-c", _script(filename)], env = env, capture_output = True, text = True)
    return proc.returncode, proc.stdout.splitlines()

def _recorded_path(lines: list[str], prefix: str) -> str:
    for line in lines:
        if line.startswith(prefix):
            return line

    raise AssertionError(f"no {prefix!r} line in the clone-step output: {lines!r}")

def _clone_target(lines: list[str]) -> str:
    return _recorded_path(lines, "STUB-GIT init -q ").split("init -q ", 1)[1]

@pytest.mark.parametrize("filename", sorted(ROUTING_STEPS))
def test_clone_path_is_per_job_unique(tmp_path: Path, filename: str) -> None:
    """Two runner slots on one host: every job clones under its own RUNNER_TEMP."""
    clone_paths = []

    for slot in ("runner-a", "runner-b"):
        runner_temp = tmp_path / slot / "_work" / "_temp"
        rc, lines = _run(tmp_path / slot, runner_temp, filename, SHA)
        clone_path = _clone_target(lines)
        assert clone_path.startswith(str(runner_temp) + os.sep), f"{filename} ({slot}): the pinned-ref clone landed on {clone_path!r}, not under its RUNNER_TEMP {str(runner_temp)!r} (MUT:shared-clone-path). A fixed path is shared by every job on the host: one job then loses on .git/shallow.lock. Output: {lines!r}"
        assert _recorded_path(lines, "STUB-RM ") == f"STUB-RM -rf {clone_path}", f"{filename} ({slot}): the cleanup does not target the clone directory. Output: {lines!r}"
        assert f"cwd={clone_path} " in _recorded_path(lines, "STUB-PYTHON3 "), f"{filename} ({slot}): the audit does not run from the cloned directory. Output: {lines!r}"
        assert rc == 0, f"{filename} ({slot}): the clone step exited {rc}. Output: {lines!r}"
        clone_paths.append(clone_path)

    assert clone_paths[0] != clone_paths[1], f"{filename}: two concurrent jobs resolve to the same clone path {clone_paths[0]!r}; the farm runs two runner slots on each host and they would collide on .git/shallow.lock"

@pytest.mark.parametrize("filename", sorted(ROUTING_STEPS))
def test_clone_path_fails_closed_without_runner_temp(tmp_path: Path, filename: str) -> None:
    """A missing RUNNER_TEMP must stop the lane (MUT:tmp-fallback), not share /tmp."""
    rc, lines = _run(tmp_path, None, filename, SHA)
    assert rc != 0, f"{filename}: the clone lane ran with RUNNER_TEMP absent (rc=0); a shared /tmp fallback put the race back. Output: {lines!r}"
    assert not any(line.startswith("STUB-GIT init ") for line in lines), f"{filename}: git init ran even though RUNNER_TEMP was absent. Output: {lines!r}"

@pytest.mark.parametrize("filename", sorted(ROUTING_STEPS))
def test_clone_stays_shallow(tmp_path: Path, filename: str) -> None:
    """Both pin lanes stay shallow (MUT:deep-clone-fetch / MUT:deep-clone-branch)."""
    rc, sha_lines = _run(tmp_path / "sha", tmp_path / "sha-rt", filename, SHA)
    fetch_line = next((line for line in sha_lines if (line.startswith("STUB-GIT -C ")) and (" fetch " in line)), None)
    assert fetch_line is not None, f"{filename}: the SHA pin lost its fetch lane: {sha_lines!r}"
    assert "--depth 1" in fetch_line, f"{filename}: the SHA pin fetches full history: {fetch_line!r}"
    assert rc == 0, f"{filename}: the SHA pin exited {rc}. Output: {sha_lines!r}"
    rc, branch_lines = _run(tmp_path / "branch", tmp_path / "branch-rt", filename, BRANCH)
    clone_line = next((line for line in branch_lines if line.startswith("STUB-GIT clone ")), None)
    assert clone_line is not None, f"{filename}: the branch pin lost its clone lane: {branch_lines!r}"
    assert "--depth 1" in clone_line, f"{filename}: the branch pin clones full history: {clone_line!r}"
    assert rc == 0, f"{filename}: the branch pin exited {rc}. Output: {branch_lines!r}"
