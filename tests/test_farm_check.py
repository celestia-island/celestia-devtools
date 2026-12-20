# py-style-ok-file: imports-at-top: tests run against a src checkout (sys.path.insert must precede the package import)
"""Tests for the farm-pollution check (main-checkout links into ``_worktree``).

The controls mirror the incident shape, not the code shape: a package-level link
into a fake worktree tree, a dangling one (the state after the worktree is
removed — when the accident is noticed), pnpm scoped and hoisted links, and the
same tree without any worktree link so the check is not merely "links exist".
The negative controls are the ones a passing-but-blind walk would fail: a
node_modules nested inside another one, a directory reached through a symlink,
and a target whose name merely contains ``_worktree`` as a substring.

One implementation, one contract: the ``--selftest`` inside the module and these
tests drive the same functions, so a control that silently stopped biting shows
up in both places.
"""

from __future__ import annotations
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from celestia_devtools.lint import farm_check  # noqa: E402

def _repo(root: Path, name: str) -> Path:
    """A minimal main-checkout shape: the name plus a ``.git`` marker."""

    repo = root / name
    (repo / ".git").mkdir(parents = True)

    return repo

def _store(root: Path, slug: str, package: str) -> Path:
    """A fake worktree store package the farm would be re-pointed at."""

    store = root / "_worktree" / "demo-repo" / slug / "node_modules" / ".pnpm" / "vue@3.5.0" / "node_modules" / package
    store.mkdir(parents = True)

    return store

def _polluted_workspace(root: Path) -> Path:
    """A workspace with one polluted repo and one clean repo."""

    polluted = _repo(root, "demo-repo")
    package = polluted / "packages" / "webui" / "node_modules"
    package.mkdir(parents = True)
    store = _store(root, "slug", "vue")
    (package / "vue").symlink_to(store)
    (package / "ghost").symlink_to(root / "_worktree" / "demo-repo" / "gone" / "node_modules" / "ghost")
    clean = _repo(root, "clean-repo")
    clean_modules = clean / "node_modules"
    clean_modules.mkdir(parents = True)
    clean_store = clean / "node_modules" / ".pnpm" / "vue@3.5.0" / "node_modules" / "vue"
    clean_store.mkdir(parents = True)
    (clean_modules / "vue").symlink_to(clean_store)

    return root

def test_polluted_repo_reports_live_and_dangling(tmp_path: Path) -> None:
    _polluted_workspace(tmp_path)
    result = farm_check.scan_workspace(tmp_path)
    assert result.repos_scanned == 2
    assert result.polluted_repos() == ["demo-repo"]
    by_path = {one.path: one for one in result.findings}
    assert sorted(by_path) == ["packages/webui/node_modules/ghost", "packages/webui/node_modules/vue"]
    assert by_path["packages/webui/node_modules/vue"].present is True
    assert by_path["packages/webui/node_modules/ghost"].present is False
    assert by_path["packages/webui/node_modules/vue"].repo == "demo-repo"

def test_clean_repo_passes(tmp_path: Path) -> None:
    _polluted_workspace(tmp_path)
    result = farm_check.scan_workspace(tmp_path, repo = "clean-repo")
    assert result.repos_scanned == 1
    assert result.findings == []
    assert result.ok() is True

def test_scoped_and_hoisted_pnpm_links_are_read(tmp_path: Path) -> None:
    polluted = _repo(tmp_path, "demo-repo")
    package = polluted / "node_modules"
    package.mkdir(parents = True)
    store = _store(tmp_path, "slug", "vue")
    scoped = package / "@celestia-island"
    scoped.mkdir()
    (scoped / "hikari").symlink_to(store)
    hoisted = package / ".pnpm" / "node_modules"
    hoisted.mkdir(parents = True)
    (hoisted / "foo").symlink_to(store)
    result = farm_check.scan_workspace(tmp_path)
    assert [one.path for one in result.findings] == ["node_modules/@celestia-island/hikari"]
    assert [one.path for one in result.residue] == ["node_modules/.pnpm/node_modules/foo"]
    assert result.polluted_repos() == ["demo-repo"]
    assert result.residue_repos() == ["demo-repo"]

def test_hoisted_residue_alone_is_clean(tmp_path: Path, capsys) -> None:
    # Behaviour claim: hoisted residue never gates a clean farm — MUT:hoisted-gate
    # (folding the hoisted layer into findings) reddens this test.
    """The 2026-12-17 ledger shape: dangling hoisted orphans do not fail a farm."""

    polluted = _repo(tmp_path, "demo-repo")
    hoisted = polluted / "node_modules" / ".pnpm" / "node_modules"
    hoisted.mkdir(parents = True)
    (hoisted / "orphan").symlink_to(tmp_path / "_worktree" / "demo-repo" / "old" / "node_modules" / "orphan")
    result = farm_check.scan_workspace(tmp_path)
    assert result.findings == []
    assert len(result.residue) == 1
    assert result.ok() is True
    assert farm_check.main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "residue: 1 link(s)" in out
    assert "FAIL:" not in out

def test_nested_node_modules_is_not_read(tmp_path: Path) -> None:
    # Behaviour claim: the walk never descends into a node_modules — MUT:nested-prune
    # (dropping the `continue` after the walk records one) reddens this test.
    polluted = _repo(tmp_path, "demo-repo")
    package = polluted / "node_modules"
    package.mkdir(parents = True)
    store = _store(tmp_path, "slug", "vue")
    nested = package / "vue-real" / "node_modules"
    nested.mkdir(parents = True)
    (nested / "inside").symlink_to(store)
    result = farm_check.scan_workspace(tmp_path)
    assert result.findings == []

def test_symlinked_directory_is_not_followed(tmp_path: Path) -> None:
    polluted = _repo(tmp_path, "demo-repo")
    outside = tmp_path / "elsewhere" / "packages" / "x" / "node_modules"
    outside.mkdir(parents = True)
    (outside / "through").symlink_to(_store(tmp_path, "slug", "vue"))
    (polluted / "packages").mkdir()
    (polluted / "packages" / "linked").symlink_to(tmp_path / "elsewhere" / "packages")
    result = farm_check.scan_workspace(tmp_path)
    assert result.findings == []

def test_worktree_mark_is_a_component_not_a_substring(tmp_path: Path) -> None:
    clean = _repo(tmp_path, "clean-repo")
    package = clean / "node_modules"
    package.mkdir()
    store = tmp_path / "not_worktree" / "pkg"
    store.mkdir(parents = True)
    (package / "pkg").symlink_to(store)
    result = farm_check.scan_workspace(tmp_path)
    assert result.findings == []

def test_repo_filter_selects_one_checkout(tmp_path: Path) -> None:
    _polluted_workspace(tmp_path)
    result = farm_check.scan_workspace(tmp_path, repo = "demo-repo")
    assert result.repos_scanned == 1
    assert result.polluted_repos() == ["demo-repo"]

def test_unknown_repo_or_empty_workspace_exits_two(tmp_path: Path) -> None:
    _polluted_workspace(tmp_path)
    assert farm_check.main(["--workspace", str(tmp_path), "--repo", "no-such-repo"]) == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    assert farm_check.main(["--workspace", str(empty)]) == 2
    assert farm_check.main(["--workspace", str(tmp_path / "missing")]) == 2

def test_clean_workspace_exits_zero(tmp_path: Path) -> None:
    clean = _repo(tmp_path, "clean-repo")
    (clean / "node_modules" / "vue").mkdir(parents = True)
    assert farm_check.main(["--workspace", str(tmp_path)]) == 0

def test_json_report_carries_the_repair_command(tmp_path: Path, capsys) -> None:
    _polluted_workspace(tmp_path)
    assert farm_check.main(["--workspace", str(tmp_path), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is False
    assert payload["repos_scanned"] == 2
    assert payload["polluted_repos"] == ["demo-repo"]
    assert len(payload["findings"]) == 2
    assert payload["repairs"]["demo-repo"] == farm_check.repair_command(tmp_path / "demo-repo")
    assert payload["repairs"]["demo-repo"] == f"cd {tmp_path / 'demo-repo'} && CI=true pnpm install --frozen-lockfile --prefer-offline"

def test_text_report_names_the_count_and_the_repair(tmp_path: Path, capsys) -> None:
    _polluted_workspace(tmp_path)
    assert farm_check.main(["--workspace", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "FAIL: 2 node_modules link(s) in 1 repo(s)" in out
    assert "report-only: nothing was deleted" in out
    assert "CI=true pnpm install --frozen-lockfile --prefer-offline" in out
    assert ("ghost" in out) and ("dangling" in out)

def test_cli_help_and_selftest() -> None:
    assert farm_check.main(["--selftest"]) == 0
    completed = subprocess.run([sys.executable, str(Path(farm_check.__file__)), "--help"], capture_output = True, text = True, timeout = 30)
    assert completed.returncode == 0
    assert "farm-check" in completed.stdout

def test_worktree_package_is_not_followed_through_symlink(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "demo-repo")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "nested").symlink_to(tmp_path / "_worktree" / "demo-repo" / "slug" / "node_modules")
    result = farm_check.scan_workspace(tmp_path)
    assert len(result.findings) == 1
    assert result.findings[0].path == "node_modules/nested"

def test_unreadable_directory_is_not_a_clean_report(tmp_path: Path, capsys) -> None:
    repo = _repo(tmp_path, "demo-repo")
    unreadable = repo / "node_modules"
    unreadable.mkdir(parents = True)
    os.chmod(unreadable, 0o000)

    try:
        result = farm_check.scan_workspace(tmp_path)
        rc = farm_check.main(["--workspace", str(tmp_path), "--json"])
    finally:
        os.chmod(unreadable, 0o755)

    if os.geteuid() == 0:
        assert result.unreadable == []
    else:
        assert result.unreadable, "a directory that could not be listed must be recorded, not judged clean"
        assert result.ok() is False
        assert result.error() is not None
        assert rc == 1, "an unreadable scan must exit 1, not read as clean"
        payload = json.loads(capsys.readouterr().out.strip())
        assert payload["ok"] is False
        assert payload["findings"] == []
        assert payload["error"]

def test_unreadable_sibling_without_git_does_not_abort(tmp_path: Path) -> None:
    """An ext4 ``lost+found`` (0700) makes ``.git`` unstat-able; it is not a checkout."""

    lost = tmp_path / "lost+found"
    lost.mkdir()
    os.chmod(lost, 0o000)
    _polluted_workspace(tmp_path)

    try:
        result = farm_check.scan_workspace(tmp_path)
    finally:
        os.chmod(lost, 0o755)

    assert result.repos_scanned == 2
    assert result.polluted_repos() == ["demo-repo"]

def test_module_selftest_passes() -> None:
    assert farm_check.selftest() == 0

# Behaviour claim: the depth cap is inclusive at MAX_TREE_DEPTH — a node_modules
# four directories down is judged, five and six down are not. MUT:depth-cap-remove
# and MUT:depth-cap-loose redden this test.
def test_depth_cap_is_pinned(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "deep-repo")
    store = _store(tmp_path, "slug", "vue")
    at_cap = repo / "a" / "b" / "c" / "d" / "node_modules"
    at_cap.mkdir(parents = True)
    (at_cap / "at_cap").symlink_to(store)
    beyond = repo / "a" / "b" / "c" / "d" / "e" / "node_modules"
    beyond.mkdir(parents = True)
    (beyond / "beyond_cap").symlink_to(store)
    deeper = repo / "a" / "b" / "c" / "d" / "e" / "f" / "node_modules"
    deeper.mkdir(parents = True)
    (deeper / "deeper").symlink_to(store)
    result = farm_check.scan_workspace(tmp_path)
    assert [one.path for one in result.findings] == ["a/b/c/d/node_modules/at_cap"]

# Behaviour claim: a plain file where a directory slot is expected is absent, not
# unreadable — MUT:nondir-unreadable reddens this test.
def test_plain_file_named_bin_or_scope_is_not_unreadable(tmp_path: Path, capsys) -> None:
    repo = _repo(tmp_path, "demo-repo")
    modules = repo / "node_modules"
    modules.mkdir()
    (modules / ".bin").write_text("not a directory\n", encoding = "utf-8")
    (modules / "@plainfile").write_text("not a directory\n", encoding = "utf-8")
    (modules / ".pnpm").mkdir()
    (modules / ".pnpm" / "node_modules").write_text("not a directory\n", encoding = "utf-8")
    result = farm_check.scan_workspace(tmp_path)
    assert result.unreadable == []
    assert result.ok() is True
    assert farm_check.main(["--workspace", str(tmp_path)]) == 0
    assert "ERROR:" not in capsys.readouterr().out

def _unreadable_result(tmp_path: Path) -> farm_check.scan_result:
    return farm_check.scan_result(workspace = tmp_path, repos_scanned = 2, unreadable = ["/x/node_modules: Permission denied", "/y/node_modules: Permission denied"])

# Behaviour claim: unreadable paths are a checked error signal, not a clean farm —
# JSON carries ok=false plus error, text says ERROR, and main() exits 1 even with
# zero findings. MUT:error-field and MUT:main-rc-unreadable redden this test.
def test_unreadable_only_sets_error_and_exits_one(tmp_path: Path, monkeypatch, capsys) -> None:
    result = _unreadable_result(tmp_path)
    assert result.ok() is False
    assert result.error() is not None
    assert result.to_dict()["error"] == result.error()
    assert result.to_dict()["ok"] is False
    assert result.to_dict()["findings"] == []
    assert "ERROR:" in farm_check.render_text(result)
    monkeypatch.setattr(farm_check, "scan_workspace", lambda *a, **k: result)
    assert farm_check.main(["--workspace", str(tmp_path), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is False
    assert payload["findings"] == []
    assert payload["error"]
    assert farm_check.main(["--workspace", str(tmp_path)]) == 1
    assert "ERROR:" in capsys.readouterr().out

def test_exit_code_maps_unreadable_to_one(tmp_path: Path) -> None:
    clean = farm_check.scan_result(workspace = tmp_path, repos_scanned = 1)
    assert farm_check.exit_code(clean) == 0
    assert farm_check.exit_code(_unreadable_result(tmp_path)) == 1

def _shim() -> Path:
    """The deployed shim the workspace calls (committed under ``_tools/``)."""

    return Path(farm_check.__file__).resolve().parents[3] / "_tools" / "farm_check.py"

def test_shim_forwards_to_the_checkout_implementation() -> None:
    shim = _shim()
    assert shim.is_file(), shim
    completed = subprocess.run([sys.executable, str(shim), "--selftest"], capture_output = True, text = True, timeout = 120)
    assert completed.returncode == 0, completed.stderr
    assert "farm-check selftest OK" in completed.stdout

def test_shim_fails_loud_without_implementation(tmp_path: Path) -> None:
    """A stale checkout must not read as a clean farm (rc 3, names the layouts)."""

    stand = tmp_path / "_tools"
    stand.mkdir()
    (stand / "farm_check.py").write_text(_shim().read_text(encoding = "utf-8"), encoding = "utf-8")
    env = dict(os.environ)
    env["CELESTIA_DEVTOOLS_SRC"] = str(tmp_path / "missing")
    completed = subprocess.run([sys.executable, str(stand / "farm_check.py"), "--repo", "x"], capture_output = True, text = True, timeout = 120, cwd = str(tmp_path), env = env)
    assert completed.returncode == 3
    assert "refuses to run a second implementation" in completed.stderr
