"""Trunk awareness for the generated callers (2026-12-26).

The caller family was rendered with `branches: [master]` baked into every
template, so the one `main`-trunk repository (celestia-island.github.io) could
only be fixed by hand — its `ci-cache.yml` sat drifted, and regenerating it
would have wired the gate to a branch that receives no push (the historical
defect; pinned below by `test_main_render_differs_only_in_the_trigger_branch`).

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
    trunk_render,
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


def test_fleet_audit_reads_a_main_trunk_repository_as_clean(tmp_path):
    # S1: fleet_audit once handed trunk_of the repo ROOT, whose parent.parent
    # walked to the workspace parent and read as master for every repository —
    # so a main-trunk repo with byte-perfect main callers reported drifted.
    from celestia_devtools.repo import fleet_audit
    repo = tmp_path / "repo"
    workflows = repo / ".github" / "workflows"
    workflows.mkdir(parents=True)
    for filename in ("commit-msg-lint.yml", "ci-cache.yml", "pr-title-check.yml", "depspec-lint.yml"):
        (workflows / filename).write_text(trunk_render(filename, "main"), encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://example.invalid/x.git"], check=True)
    subprocess.run(["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", ".github"], check=True)
    # core.hooksPath= disables the family commit hooks for the fixture commit.
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@invalid", "-c", "user.name=t", "-c", "core.hooksPath=", "commit", "-q", "-m", "init"],
        check=True,
    )
    report = fleet_audit.scan_repository(repo)
    assert not [p for p in report.problems if "drifted" in p], report.problems


def test_a_main_trunk_alias_counts_as_in_place(tmp_path):
    # S2a: the alias checks once re-rendered an ALREADY-rendered constant, so
    # the trunk was an identity call: a main repo whose cache-policy.yml carries
    # the byte-perfect main ci-cache caller was told ci-cache.yml is MISSING —
    # following that advice installs a second caller for the same check.
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "cache-policy.yml").write_text(trunk_render("ci-cache.yml", "main"), encoding="utf-8")
    missing = [p for p in init_mod.workflow_drift_problems(workflows, "main") if "ci-cache.yml" in p]
    assert not missing, missing  # the main-form alias counts as in place
    warnings = init_mod.alias_warnings(workflows, "main")
    assert any("present only as cache-policy.yml" in w for w in warnings), warnings
    assert not init_mod.alias_warnings(workflows, "master")


def test_trunk_flag_rejects_a_yaml_broadening_value(monkeypatch):
    # S2b: `--trunk 'main, "*"'` would parse as branches: ['main', '*'].
    import sys as _sys
    monkeypatch.setattr(_sys, "argv", ["init", "--trunk", 'main, "*"'])
    assert init_mod.main() == 2
    monkeypatch.setattr(_sys, "argv", ["init", "--trunk", "release/*"])
    assert init_mod.main() == 2
    monkeypatch.setattr(_sys, "argv", ["init", "--trunk", "__TRUNK__"])
    assert init_mod.main() == 2


def test_an_auto_detected_unrenderable_trunk_is_refused(tmp_path):
    # S2 (mutation lane): only --trunk was validated; a legal git branch such as
    # `x]y` or `x,y` read from origin/HEAD was rendered bare into
    # `branches: [...]`, writing a file that does not parse (or broadening the
    # trigger) — and the drift check compared against the same bad render and
    # read it clean. render_caller is the single place a trunk lands in bytes,
    # so it refuses what cannot be rendered, flag or detection alike.
    # MUT:drop-render-validation (render_caller skips check_trunk) reds this.
    import pytest
    repo = tmp_path / "repo"
    repo.mkdir()  # no workflows dir: the up-front check must not even create it
    subprocess.run(["git", "init", "-q", "-b", "x]y"], cwd=repo, check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://example.invalid/x.git"], check=True)
    subprocess.run(["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/x]y"], check=True)
    assert trunk_of(repo / ".github" / "workflows") == "x]y"
    with pytest.raises(ValueError, match="renderable"):
        init_mod._ensure_workflows(repo, force=True, gates=(), trunk=None)
    # Up front, before mkdir: nothing is left behind, not even the directory.
    assert not (repo / ".github").exists()
    with pytest.raises(ValueError):
        render_caller(TEMPLATE_SOURCES["ci-cache.yml"], REF, "x,y")


def test_the_drift_message_names_the_trunk_canonical_size(tmp_path):
    # S3: the message printed the master canonical size even for a main repo.
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci-cache.yml").write_text("name: edited\n", encoding="utf-8")
    problems = init_mod.workflow_drift_problems(workflows, "main")
    msg = [p for p in problems if "ci-cache.yml drifted" in p][0]
    assert f"canonical {len(trunk_render('ci-cache.yml', 'main').encode('utf-8'))} B" in msg


def test_a_check_on_an_unrenderable_trunk_reports_the_repo_instead_of_raising(tmp_path):
    # S3 (adversarial lane): the write path is right to raise, but a read must
    # not crash — `init --check` showed a raw traceback and a workspace fleet
    # audit died on the one odd repository. The repository is reported.
    from celestia_devtools.repo import fleet_audit
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    # A real devtools caller and a real opt-in gate file, so the unpinned and
    # opt-in channels actually reach caller_render_state — with only a bare
    # ci.yml their guards were asserted vacuously (mutation lane: removing
    # either guard left every test green while a carrying repo raised).
    workflows = repo / ".github" / "workflows"
    (workflows / "ci.yml").write_text("name: ci\n", encoding="utf-8")  # git tracks no empty dir
    (workflows / "commit-msg-lint.yml").write_text(render_caller(TEMPLATE_SOURCES["commit-msg-lint.yml"], REF, "main"), encoding="utf-8")
    (workflows / "p0-gate.yml").write_text(render_caller(TEMPLATE_SOURCES["p0-gate.yml"], REF, "main"), encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "x]y"], cwd=repo, check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://example.invalid/x.git"], check=True)
    subprocess.run(["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/x]y"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", ".github"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@invalid", "-c", "user.name=t", "-c", "core.hooksPath=", "commit", "-q", "-m", "init"], check=True)
    workflows = repo / ".github" / "workflows"
    problems = init_mod.workflow_drift_problems(workflows)
    assert len(problems) == 1 and "trigger branch from origin/HEAD" in problems[0], problems
    assert init_mod.alias_warnings(workflows) == []
    assert init_mod.opt_in_drift_warnings(workflows) == []
    assert init_mod.unpinned_caller_warnings(workflows) == []
    report = fleet_audit.scan_repository(repo)
    assert any("trigger branch from origin/HEAD" in p for p in report.problems), report.problems
