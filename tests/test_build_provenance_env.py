"""_provenance_env: CELESTIA_BUILD_* derived from the repo's git."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from celestia_devtools.env.daemon import _provenance_env


def _git(repo: Path, *args: str) -> None:
    # The workspace installs repo-level hooks (domain-leak, commit-msg lint)
    # that refuse to run outside a registered repo; a throwaway fixture must
    # not inherit them.
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd = repo, check = True, capture_output = True,
    )


def test_a_git_repo_yields_branch_commit_time_and_dirty(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "feature-x")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "f").write_text("1")
    _git(tmp_path, "add", "f")
    _git(tmp_path, "commit", "-q", "-m", "init")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd = tmp_path, capture_output = True, text = True).stdout.strip()

    clean = _provenance_env(tmp_path)
    assert clean["CELESTIA_BUILD_COMMIT"] == commit
    assert clean["CELESTIA_BUILD_BRANCH"] == "feature-x"
    assert clean["CELESTIA_BUILD_DIRTY"] == "0"
    assert clean["CELESTIA_BUILD_TIME"], "a build time must be stamped"

    (tmp_path / "f").write_text("2")
    assert _provenance_env(tmp_path)["CELESTIA_BUILD_DIRTY"] == "1"


def test_no_git_leaves_the_environment_untouched(tmp_path: Path) -> None:
    env = _provenance_env(tmp_path)
    assert not any(k.startswith("CELESTIA_BUILD_") for k in env), env


def test_the_callers_own_environment_is_preserved(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "b")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "f").write_text("1")
    _git(tmp_path, "add", "f")
    _git(tmp_path, "commit", "-q", "-m", "init")
    os.environ["CELESTIA_TEST_MARKER"] = "kept"
    try:
        env = _provenance_env(tmp_path)
        assert env["CELESTIA_TEST_MARKER"] == "kept"
    finally:
        del os.environ["CELESTIA_TEST_MARKER"]
