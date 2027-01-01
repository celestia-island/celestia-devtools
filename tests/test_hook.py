#!/usr/bin/env python3
"""Tests for hook lifecycle management (``celestia_devtools.vcs.hook``)."""

import subprocess
import sys
import tempfile
from pathlib import Path
import pytest
from celestia_devtools.vcs import hook

@pytest.fixture
def tmp_git_repo():
    """Create a temporary directory with a .git/hooks subdirectory."""

    with tempfile.TemporaryDirectory() as tmp:
        hooks_dir = Path(tmp) / ".git" / "hooks"
        hooks_dir.mkdir(parents = True)
        yield Path(tmp)

class test_install_hook:
    def test_installs_and_writes_sentinel(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook.install_hook(hook_path)
        content = hook_path.read_text(encoding = "utf-8")
        assert hook.HOOK_SENTINEL in content
        assert "@DEVTOOLS_BIN@" not in content  # substituted

    def test_refuses_overwrite_non_managed(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook_path.write_text("#!/bin/bash\necho custom")

        with pytest.raises(SystemExit):
            hook.install_hook(hook_path, force = False)

    def test_force_overwrites_non_managed(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook_path.write_text("#!/bin/bash\necho custom")
        hook.install_hook(hook_path, force = True)
        content = hook_path.read_text(encoding = "utf-8")
        assert hook.HOOK_SENTINEL in content

    def test_reinstalls_own_managed_hook(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook.install_hook(hook_path)
        # reinstall without force should succeed (own managed)
        hook.install_hook(hook_path, force = False)
        content = hook_path.read_text(encoding = "utf-8")
        assert hook.HOOK_SENTINEL in content

    def test_refuses_noa_managed_overwrite(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook_path.write_text("#!/bin/bash\n# noa-managed\n echo noa")

        with pytest.raises(SystemExit):
            hook.install_hook(hook_path, force = False)

class test_uninstall_hook:
    def test_uninstalls_managed_hook(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook.install_hook(hook_path)
        assert hook_path.is_file()
        hook.uninstall_hook(hook_path)
        assert not hook_path.exists()

    def test_refuses_uninstall_non_managed(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook_path.write_text("#!/bin/bash\necho custom")

        with pytest.raises(SystemExit):
            hook.uninstall_hook(hook_path, force = False)

    def test_force_uninstalls_non_managed(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook_path.write_text("#!/bin/bash\necho custom")
        hook.uninstall_hook(hook_path, force = True)
        assert not hook_path.exists()

class test_check_hook:
    def test_up_to_date_passes(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook.install_hook(hook_path)
        rc = hook.check_hook(hook_path)
        assert rc == 0

    def test_missing_fails(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        rc = hook.check_hook(hook_path)
        assert rc == 1

    def test_drifted_fails(self, tmp_git_repo):
        hook_path = tmp_git_repo / ".git" / "hooks" / "commit-msg"
        hook.install_hook(hook_path)
        # overwrite to cause drift
        hook_path.write_text("# celestia-devtools-managed\n# changed content")
        rc = hook.check_hook(hook_path)
        assert rc == 1

class test_show_template:
    def test_contains_sentinel(self):
        template = hook.show_template()
        assert hook.HOOK_SENTINEL in template
        assert "@DEVTOOLS_BIN@" not in template  # substituted

class test_throwaway_carveout:
    """W350: the installed hook releases a temp-dir repository with no origin
    and keeps refusing everywhere else (same two conditions as the pre-commit
    domain-leak gate)."""
    def _installed(self, tmp_path):
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        hook_path = hooks / "commit-msg"
        hook.install_hook(hook_path, devtools_bin = f"{sys.executable} -m celestia_devtools")
        hook_path.chmod(0o755)
        return hooks

    def _repo(self, path):
        path.mkdir()
        subprocess.run(["git", "init", "-q", str(path)], check = True)
        subprocess.run(["git", "-C", str(path), "config", "user.email", "t@t"], check = True)
        subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check = True)
        (path / "a.txt").write_text("hi\n")
        subprocess.run(["git", "-C", str(path), "add", "."], check = True)
        return path

    def _commit(self, repo, hooks, message = "init"):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", f"core.hooksPath={hooks}", "commit", "-m", message],
            capture_output = True, text = True)

    def test_template_carries_the_carveout(self):
        template = hook.show_template()
        assert "throwaway repository under the temp dir with no origin" in template
        # The carve-out sits after the documented skip switch and before the lint call.
        assert template.index("CELESTIA_COMMIT_MSG_SKIP") < template.index("throwaway repository") < template.index("commit-msg-lint check")

    def test_temp_repo_without_origin_is_released(self, tmp_path):
        hooks = self._installed(tmp_path)
        repo = self._repo(tmp_path / "under-tmp")
        r = self._commit(repo, hooks)
        assert r.returncode == 0, r.stderr
        assert "lint released" in r.stderr
        assert subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output = True).returncode == 0

    def test_temp_repo_with_origin_still_lints(self, tmp_path):
        hooks = self._installed(tmp_path)
        repo = self._repo(tmp_path / "with-origin")
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://gitlab.example.com/other/x.git"], check = True)
        r = self._commit(repo, hooks)
        assert r.returncode != 0
        assert "lint released" not in r.stderr

    def test_temp_repo_with_origin_accepts_a_valid_message(self, tmp_path):
        # The lint still runs there, so a conforming message must pass.
        hooks = self._installed(tmp_path)
        repo = self._repo(tmp_path / "with-origin-ok")
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://gitlab.example.com/other/x.git"], check = True)
        r = self._commit(repo, hooks, "🐛 Fix the parser crash.")
        assert r.returncode == 0, r.stderr
        assert "lint released" not in r.stderr

    def test_carveout_requires_the_temp_dir(self, tmp_path, monkeypatch):
        # The carve-out reads the temp roots from the environment AND the fixed
        # /tmp fallback. Pinning every variable to an unrelated root and placing
        # the repository outside /tmp proves the directory condition is real: the
        # same origin-less repository is then refused. (Skipped where the pytest
        # tmp dir itself lives under /tmp, since the repository cannot escape it.)
        if Path(tmp_path).resolve().is_relative_to(Path("/tmp")):
            pytest.skip("pytest tmp dir is under /tmp; the fixed fallback would release it")
        hooks = self._installed(tmp_path)
        repo = self._repo(tmp_path / "not-temp")
        unrelated = tmp_path / "unrelated"
        unrelated.mkdir()
        for var in ("TMPDIR", "TEMP", "TMP"):
            monkeypatch.setenv(var, str(unrelated))
        r = self._commit(repo, hooks)
        assert r.returncode != 0
        assert "lint released" not in r.stderr


class test_resolve_devtools_bin:
    def test_explicit_bin(self):
        bin_val = hook._resolve_devtools_bin("celestia-devtools")
        assert bin_val == "celestia-devtools"

    def test_fallback(self):
        bin_val = hook._resolve_devtools_bin(None)
        # Should contain either 'celestia-devtools' or 'python'
        assert ("celestia" in bin_val.lower()) or ("python" in bin_val.lower())
