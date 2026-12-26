"""Trunk awareness for the generated callers (2026-12-26).

The caller family was rendered with `branches: [master]` baked into every
template, so the one `main`-trunk repository (celestia-island.github.io) could
only be fixed by hand — its `ci-cache.yml` sat drifted, and regenerating it
would have wired the gate to a branch that never receives the push.

Pinned here:

* the templates carry a `__TRUNK__` marker and NOT a literal branch name;
* the default render is `master`, byte-identical to the historical template —
  the un-migrated fleet must not move when trunk awareness lands;
* `--trunk main` renders exactly the `main` form, and the two differ only in
  the trigger-branch lines;
* `trunk_of` reads `origin/HEAD` and falls back to `master`;
* a `main` caller classifies clean under `trunk='main'` and is not clean under
  the default, so the audit cannot read a main repo as canonical by accident.
"""

from __future__ import annotations

import subprocess

from celestia_devtools.repo import init as init_mod
from celestia_devtools.repo.init import (
    PINNED_DEVTOOLS_REF,
    TEMPLATE_SOURCES,
    _TRUNK_MARKER,
    caller_render_state,
    render_caller,
    trunk_of,
)

REF = PINNED_DEVTOOLS_REF


def test_every_branch_filtered_template_uses_the_marker():
    """Every `push: branches:` must come from the marker; a template with no
    branch filter (dispatch-only, or push on any branch) is trunk-agnostic by
    design and carries none."""
    marked = 0
    for filename, template in TEMPLATE_SOURCES.items():
        if "branches:" in template:
            assert _TRUNK_MARKER in template, filename
            marked += 1
        else:
            assert _TRUNK_MARKER not in template, filename
    assert marked == 6


def test_the_default_render_is_master_and_byte_identical():
    # The historical bytes: trunk awareness must not move a single byte of the
    # master render, or every un-migrated repository reads as drifted.
    for filename, template in TEMPLATE_SOURCES.items():
        default = render_caller(template, REF)
        explicit = render_caller(template, REF, "master")
        assert default == explicit, filename
        assert _TRUNK_MARKER not in default, filename


def test_main_render_differs_only_in_the_trigger_branch():
    for filename, template in TEMPLATE_SOURCES.items():
        master = render_caller(template, REF)
        main = render_caller(template, REF, "main")
        if "branches:" not in template:
            assert main == master, filename  # trunk-agnostic: same bytes
            continue
        assert main != master, filename
        assert main.replace("main", "master") == master, filename


def test_trunk_of_reads_origin_head(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://example.invalid/x.git"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
        check=True,
    )
    assert trunk_of(repo / ".github" / "workflows") == "main"


def test_trunk_of_falls_back_to_master_without_a_remote_head(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    assert trunk_of(repo / ".github" / "workflows") == "master"


def test_a_main_caller_is_clean_under_its_own_trunk_only():
    template = TEMPLATE_SOURCES["ci-cache.yml"]
    main_text = render_caller(template, REF, "main")
    assert caller_render_state(main_text, template, "main")[0] == "clean"
    assert caller_render_state(main_text, template, "master")[0] != "clean"


def test_init_trunk_main_writes_main_callers_and_checks_clean(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    init_mod._ensure_workflows(repo, force=True, gates=("depspec",), trunk="main")
    written = (repo / ".github" / "workflows" / "ci-cache.yml").read_text(encoding="utf-8")
    assert "branches: [main]" in written
    assert "branches: [master]" not in written
    depspec = (repo / ".github" / "workflows" / "depspec-lint.yml").read_text(encoding="utf-8")
    assert "      - main" in depspec
    problems = init_mod.workflow_drift_problems(repo / ".github" / "workflows", "main")
    assert not [p for p in problems if "depspec-lint" in p], problems
