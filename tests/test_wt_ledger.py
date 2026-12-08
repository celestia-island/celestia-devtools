"""Tests for vcs.wt_ledger and for the marker call site in ``_tools/wt_new.py``.

Each fixture builds a throwaway git repository under ``tmp_path`` and hands
 ``wt_ledger`` only paths inside it. The git calls pass ``-c core.hooksPath=``
 (the shape ``test_branch_sweep`` uses), so the org commit-msg hook installed as
 this machine's global ``core.hooksPath`` cannot reject the fixture commits.

The three end-to-end tests drive the REAL ``celestia-devtools/_tools/wt_new.py``
as a subprocess. They strip ``PYTHONPATH`` from the child environment on purpose:
the first version of this file passed it through, so the script found the helper
through ``sys.path`` even when the loader was broken — every test stayed green
while the production path was dead.
"""

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
import pytest
from celestia_devtools.vcs import wt_ledger

#: This checkout's ``src`` — where the helper a production run would load lives.
DEVTOOLS_SRC = Path(__file__).resolve().parents[1] / "src"

def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(repo), *args], check = False, capture_output = True, text = True, encoding = "utf-8", errors = "replace")
    return done.stdout.strip()

@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "main"
    root.mkdir()
    _git(root, "init", "-b", "master")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "tester")
    (root / "base.txt").write_text("base\n", encoding = "utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "base")
    return root

@pytest.fixture()
def worktree(repo: Path, tmp_path: Path) -> Path:
    lane = tmp_path / "lane"
    lane.mkdir()
    target = lane / "owner-fixture"
    _git(repo, "worktree", "add", "-q", "-b", "owner-fixture", str(target))
    return target

def _write_record(worktree: Path, **overrides) -> dict:
    record = wt_ledger.build_owner_record("celestia-devtools", "owner-fixture", worktree, label = "tester")
    record.update(overrides)
    return record

# ----------------------------------------------------------------- the record

def test_owner_marker_lands_in_worktree_admin_dir(worktree: Path) -> None:
    # MUT:marker-path-primary — moving the record to the worktree root reddens this.
    record = _write_record(worktree)
    written = wt_ledger.write_owner(worktree, record)
    assert written["errors"] == []
    common = wt_ledger.common_git_dir(worktree)
    slug = wt_ledger.worktree_name(worktree)
    assert written["primary"] == str(common / "worktrees" / slug / "wt-owner.json")
    assert (common / "worktrees" / slug / "wt-owner.json").is_file()
    payload = json.loads(Path(written["primary"]).read_text(encoding = "utf-8"))
    assert payload["schema"] == 1
    assert payload["worktree_realpath"] == os.path.realpath(str(worktree))

def test_owner_marker_does_not_dirty_the_worktree(worktree: Path) -> None:
    # MUT:marker-into-working-tree — writing the record under the worktree root
    # reddens this: the record would show up as an untracked file in `git status`
    # and in `worktree list --porcelain`, which every tree-clean check samples.
    before = _git(worktree, "status", "--porcelain")
    wt_ledger.write_owner(worktree, _write_record(worktree))
    after = _git(worktree, "status", "--porcelain")
    assert (before, after) == ("", "")
    listed = _git(worktree, "worktree", "list", "--porcelain")
    assert "wt-owner" not in listed

def test_no_record_for_a_tree_that_was_never_created(tmp_path: Path) -> None:
    # MUT:record-invented — SURVIVED, uncovered path: inventing a slug for a
    # path git never registered is not reached by this test; it is reported as
    # surviving rather than claimed as a kill, and PR-2 will cover it.
    never_created = tmp_path / "lane2" / "absent"
    assert wt_ledger.owner_record_path(never_created) is None
    assert wt_ledger.read_owner(never_created)["present"] is False

def test_marker_write_failure_is_reported_not_raised(worktree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:marker-write-raises — letting the OSError escape reddens this.
    def boom(*_args, **_kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(wt_ledger, "_write_json", boom)
    written = wt_ledger.write_owner(worktree, _write_record(worktree))
    assert written["primary"] is None
    assert written["errors"]
    assert "read-only filesystem" in written["errors"][0]

def test_partial_success_is_a_note_not_silence(worktree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:fallback-failure-silent — dropping the note reddens this. The primary
    # record is written, so the outcome must not read as "not written" either.
    real_write = wt_ledger._write_json

    def primary_ok_fallback_fails(path, payload):
        if str(path).endswith(wt_ledger.OWNER_NAME):
            return real_write(path, payload)

        return f"cannot write {path}: permission denied"

    monkeypatch.setattr(wt_ledger, "_write_json", primary_ok_fallback_fails)
    written = wt_ledger.write_owner(worktree, _write_record(worktree))
    assert written["primary"] is not None
    assert written["fallback"] is None
    assert written["errors"]
    assert any("surviving copy failed" in note for note in written["notes"])

def test_record_round_trip_and_realpath_guard(worktree: Path) -> None:
    # MUT:record-trust-blank — trusting a record whose worktree_realpath names
    # a different directory reddens this (degrade to "no record", never to
    # somebody else's record).
    record = _write_record(worktree)
    wt_ledger.write_owner(worktree, record)
    found = wt_ledger.read_owner(worktree)
    assert found["present"] is True
    assert found["record"]["branch"] == "owner-fixture"
    record["worktree_realpath"] = "/somewhere/else"
    wt_ledger.write_owner(worktree, record)
    assert wt_ledger.read_owner(worktree)["present"] is False

def test_fallback_realpath_is_checked_too(worktree: Path) -> None:
    # MUT:fallback-realpath-unchecked — accepting the surviving copy without
    # comparing its realpath reddens this: after the admin directory is gone the
    # stale copy must degrade to "no record", not answer for the tree.
    recorded = _write_record(worktree)
    written = wt_ledger.write_owner(worktree, recorded)
    fallback = Path(written["fallback"])
    stale = json.loads(fallback.read_text(encoding = "utf-8"))
    stale["worktree_realpath"] = "/somewhere/else"
    fallback.write_text(json.dumps(stale), encoding = "utf-8")
    common = wt_ledger.common_git_dir(worktree)
    (common / "worktrees" / wt_ledger.worktree_name(worktree) / "wt-owner.json").unlink()
    assert wt_ledger.read_owner(worktree)["present"] is False

def test_fallback_copy_survives_the_admin_dir(worktree: Path) -> None:
    # MUT:fallback-not-written — dropping the surviving copy reddens this; it
    # is the copy that would still name the owner after a removal deletes
    # <common>/worktrees/<slug>/.
    record = _write_record(worktree)
    written = wt_ledger.write_owner(worktree, record)
    assert written["fallback"] is not None
    common = wt_ledger.common_git_dir(worktree)
    slug = wt_ledger.worktree_name(worktree)
    (common / "worktrees" / slug / "wt-owner.json").unlink()
    found = wt_ledger.read_owner(worktree)
    assert found["present"] is True
    assert found["source"] == "fallback"

def test_worktree_name_follows_the_gitdir_back_pointer(worktree: Path, tmp_path: Path) -> None:
    # MUT:slug-from-dirname — reading the slug from the directory name reddens
    # this after a `git worktree move` (the admin directory keeps its old name).
    common = wt_ledger.common_git_dir(worktree)
    moved = tmp_path / "lane" / "renamed-fixture"
    assert _git(worktree, "worktree", "move", str(worktree), str(moved)) == ""
    slug = wt_ledger.worktree_name(moved)
    assert slug == "owner-fixture"
    assert (common / "worktrees" / slug).is_dir()

def test_session_identity_is_whitelisted(monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:env-dumped-wholesale — recording all of os.environ reddens this.
    monkeypatch.setenv("GH_TOKEN", "ghp_" + ("A" * 20))
    monkeypatch.setenv("DSH_SESSION_ID", "session-probe")
    identity = wt_ledger.session_identity()
    assert identity["session_id"] == "session-probe"
    assert "GH_TOKEN" not in json.dumps(identity)
    assert "ghp_" not in json.dumps(identity)

def test_session_identity_records_real_pid_and_uid(monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:identity-values-hardcoded — recording constants instead of the live
    # values reddens this (the record must name the process that created it).
    identity = wt_ledger.session_identity()
    assert identity["ppid"] == os.getppid()
    assert identity["uid"] == os.getuid()

def test_redact_masks_credential_shapes_and_addresses() -> None:
    # MUT:redaction-not-applied — returning the input unchanged reddens this.
    cases = {}
    cases["bare-ghp"] = "x ghp_" + ("b" * 20)
    cases["assignment"] = "TOKEN=ghp_" + ("c" * 20)
    cases["bearer"] = "Authorization: Bearer abcdef0123456789"
    cases["userinfo"] = "https://user:pw@example.com/x"
    cases["ipv4"] = "host 192.0.2.17 up"
    cases["ipv6"] = "host 2001:db8::1 up"
    cases["akia"] = "AKIAIOSFODNN7EXAMPLE"
    cases["password"] = "password=hunter2"

    for name, text in cases.items():
        masked = wt_ledger.redact(text)
        assert masked != text, name

        for secret in ("ghp_", "abcdef0123456789", "user:pw", "192.0.2.17", "2001:db8::1", "AKIAIOSFODNN7EXAMPLE", "hunter2"):
            assert (secret not in masked) or (secret not in text), name

# --------------------------------------------------------------------- audit

def test_audit_line_is_append_only_and_parseable(tmp_path: Path, worktree: Path) -> None:
    # MUT:audit-truncates — opening the trail for writing instead of appending
    # reddens this; so does writing several lines per call.
    directory = tmp_path / "audit"
    wt_ledger.ensure_audit_dir(directory)
    record = wt_ledger.audit_record(tool = "wt_cleanup", tool_path = "src/celestia_devtools/vcs/wt_cleanup.py", worktree = worktree, phase = "pre", reason_code = "stale-merged", switches = ["--detach-ok"])
    first = wt_ledger.audit_append(record, directory = directory)
    wt_ledger.audit_append({**record, "phase": "post", "result": "removed"}, directory = directory)
    lines = first.read_text(encoding = "utf-8").splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["phase"] for line in lines] == ["pre", "post"]
    assert json.loads(lines[0])["reason"] == {"code": "stale-merged", "switches": ["--detach-ok"]}

def test_audit_rejects_an_oversized_line_without_writing(tmp_path: Path, worktree: Path) -> None:
    # MUT:audit-truncates-oversize — truncating instead of refusing reddens
    # this twice over: the value would land and the file would change.
    directory = tmp_path / "audit-oversize"
    wt_ledger.ensure_audit_dir(directory)
    payload = {"schema": 1, "phase": "blocked", "note": "\u6f22" * 4000}

    with pytest.raises(ValueError):
        wt_ledger.audit_append(payload, directory = directory)

    assert not any(directory.iterdir())

def test_audit_dir_created_0700_when_absent(tmp_path: Path) -> None:
    # MUT:audit-world-readable — dropping the 0700 mode reddens this.
    directory = tmp_path / "audit-new"
    assert not directory.exists()
    wt_ledger.ensure_audit_dir(directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700

def test_audit_dir_with_other_mode_is_refused_not_chmodded(tmp_path: Path) -> None:
    # MUT:audit-dir-chmodded — silently tightening somebody else's directory
    # reddens this: the error must surface and the mode must stay untouched.
    directory = tmp_path / "audit-existing"
    directory.mkdir()
    os.chmod(directory, 0o755)

    with pytest.raises(PermissionError):
        wt_ledger.ensure_audit_dir(directory)

    assert stat.S_IMODE(directory.stat().st_mode) == 0o755

def test_audit_append_fsyncs(tmp_path: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:audit-no-fsync — dropping the fsync reddens this: the caller treats
    # "written" as durable enough to delete a tree behind it.
    directory = tmp_path / "audit-fsync"
    wt_ledger.ensure_audit_dir(directory)
    seen: list[int] = []
    real_fsync = os.fsync

    def spy(fd):
        seen.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    wt_ledger.audit_append({"schema": 1, "phase": "pre"}, directory = directory)
    assert seen

def test_audit_record_refuses_free_text_reason(tmp_path: Path, worktree: Path) -> None:
    # MUT:reason-free-text — accepting an arbitrary reason string reddens this:
    # the trail must stay countable and must not smuggle command lines.
    with pytest.raises(ValueError):
        wt_ledger.audit_record(tool = "wt_cleanup", tool_path = "/x", worktree = worktree, phase = "pre", reason_code = "--older-than-days 0 --json; rm -rf")

def test_audit_payload_never_carries_a_credential_or_ip(tmp_path: Path, worktree: Path) -> None:
    # MUT:audit-skips-redaction — writing values verbatim reddens this.
    directory = tmp_path / "audit-redact"
    wt_ledger.ensure_audit_dir(directory)
    record = wt_ledger.audit_record(tool = "wt_cleanup", tool_path = "/x/TOKEN=ghp_" + ("c" * 20), worktree = worktree, phase = "pre", reason_code = "batch")
    record["worktree"]["head"] = "192.0.2.99"
    text = wt_ledger.audit_append(record, directory = directory).read_text(encoding = "utf-8")
    assert "ghp_" not in text
    assert "192.0.2.99" not in text

def test_audit_snapshot_keeps_the_whole_roster(tmp_path: Path, worktree: Path) -> None:
    # MUT:snapshot-only-candidates — snapshotting just the removal set reddens this.
    directory = tmp_path / "audit-snapshot"
    wt_ledger.ensure_audit_dir(directory)
    porcelain = _git(worktree, "worktree", "list", "--porcelain")
    path = wt_ledger.audit_snapshot(porcelain, tool = "wt_cleanup", reason_code = "batch", directory = directory)
    entries = [json.loads(line) for line in path.read_text(encoding = "utf-8").splitlines()]
    assert entries[0]["kind"] == "snapshot"
    body = [entry for entry in entries if "line" in entry]
    assert len(body) == len(porcelain.splitlines())
    assert any("branch refs/heads/owner-fixture" in entry["line"] for entry in body)

# ------------------------------------------------- the call site in wt_new.py
# The tests above drive the helper directly. The ones below drive the REAL
# `celestia-devtools/_tools/wt_new.py` as a subprocess: without them, deleting
# the `mark_owner(...)` line from `main()` would leave every one of them green,
# because the helper is only reachable through that line.
def _fixture_workspace(tmp_path: Path, *, mirror_helper: bool) -> tuple[Path, Path]:
    """A workspace-shaped tree outside the real one.

    ``<root>/_tools/wt_new.py`` is the real script. The helper is reachable only
    through the layouts the script documents: ``<root>/celestia-devtools/src``
    (sibling checkout) — populated when ``mirror_helper`` is set.
    """
    fake = tmp_path / "fake"
    (fake / "_tools").mkdir(parents = True)
    mirror_tools = fake / "celestia-devtools" / "_tools"
    mirror_tools.mkdir(parents = True)
    sibling_src = fake / "celestia-devtools" / "src"
    sibling_src.mkdir(parents = True)
    mirror = Path(__file__).resolve().parents[1] / "_tools" / "wt_new.py"
    (mirror_tools / "wt_new.py").write_bytes(mirror.read_bytes())
    (fake / "_tools" / "wt_new.py").write_bytes(mirror.read_bytes())

    if mirror_helper:
        shutil.copytree(DEVTOOLS_SRC / "celestia_devtools", sibling_src / "celestia_devtools", dirs_exist_ok = True, ignore = shutil.ignore_patterns("__pycache__"))

    # The real wt_link verifies links against /mnt/work/codespace/_worktree only,
    # so it is stubbed here: link verification has its own suite, and the step
    # this test is about is what happens after a successful create.
    stub = "import sys\nmode = sys.argv[1] if len(sys.argv) > 1 else ''\n"
    stub += "print('[wt-link-stub] OK' if mode == 'verify' else '[wt-link-stub] worktree')\n"
    (fake / "_tools" / "wt_link.py").write_text(stub, encoding = "utf-8")
    bare = tmp_path / "origin" / "repo.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(bare)], check = True, capture_output = True)
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "master")
    _git(seed, "config", "user.email", "fixture@example.com")
    _git(seed, "config", "user.name", "fixture")
    (seed / "README.md").write_text("fixture\n", encoding = "utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "seed")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-q", "origin", "master")
    _git(seed, "symbolic-ref", "HEAD", "refs/heads/master")
    repo = fake / "fixture-repo"
    _git(tmp_path, "clone", "-q", str(bare), str(repo))
    _git(repo, "config", "user.email", "fixture@example.com")
    _git(repo, "config", "user.name", "fixture")
    _git(repo, "checkout", "-q", "-B", "master", "origin/master")
    return fake, repo

def _create(fake: Path, extra_env: dict[str, str] | None = None, script: str | None = None) -> subprocess.CompletedProcess:
    """Run the real script with a child environment that carries NO PYTHONPATH."""
    environment = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "CELESTIA_DEVTOOLS_SRC", "WT_NEW_WORKSPACE")}
    environment["WT_NEW_TEST_SEAM"] = "1"
    environment["WT_NEW_WORKSPACE"] = str(fake)
    environment.update(extra_env or {})
    target = str(fake / "_tools" / "wt_new.py") if script is None else script
    return subprocess.run([sys.executable, target, "fixture-repo", "pinned"], capture_output = True, text = True, encoding = "utf-8", errors = "replace", env = environment, timeout = 300)

def _marker(repo: Path) -> Path:
    return repo / ".git" / "worktrees" / "pinned" / "wt-owner.json"

def test_wt_new_main_writes_the_owner_marker_default_layout(tmp_path: Path) -> None:
    # MUT:call-site-dropped — deleting the mark_owner() call from main() reddens
    # this. MUT:loader-import-module — putting back
    # importlib.import_module(name, source) also reddens it: that call ignores
    # the second argument and searches sys.path, which this child does not have.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = True)
    done = _create(fake)
    assert done.returncode == 0, done.stderr
    assert "WARN owner marker" not in done.stderr
    assert _marker(repo).is_file()
    payload = json.loads(_marker(repo).read_text(encoding = "utf-8"))
    assert payload["slug"] == "pinned"
    assert payload["repo"] == "fixture-repo"
    assert payload["worktree_realpath"] == os.path.realpath(str(fake / "_worktree" / "fixture-repo" / "pinned"))

def test_wt_new_main_loads_the_helper_from_folder_itself(tmp_path: Path) -> None:
    # The second documented layout: a celestia-devtools worktree has the script
    # at <repo>/_tools/wt_new.py and the package at <repo>/src.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = False)
    checkout = fake / "celestia-devtools"
    shutil.copytree(DEVTOOLS_SRC / "celestia_devtools", checkout / "src" / "celestia_devtools", dirs_exist_ok = True, ignore = shutil.ignore_patterns("__pycache__"))
    done = _create(fake, script = str(checkout / "_tools" / "wt_new.py"))
    assert done.returncode == 0, done.stderr
    assert "WARN owner marker" not in done.stderr
    assert _marker(repo).is_file()

def test_wt_new_main_warns_and_creates_anyway_without_the_helper(tmp_path: Path) -> None:
    # MUT:marker-made-fatal — turning the marker failure into a non-zero exit
    # reddens this. Negative control for the test above: same command, helper
    # unreachable (no sibling src), so a WARN appears and the create still wins.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = False)
    done = _create(fake)
    assert done.returncode == 0, done.stderr
    assert "WARN owner marker" in done.stderr
    assert "worktree ready" in done.stdout
    assert not _marker(repo).exists()

def test_wt_new_main_survives_a_helper_that_raises(tmp_path: Path) -> None:
    # MUT:marker-exception-fatal — letting the helper's exception escape
    # reddens this. The seam writes a helper that raises on import-time call.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = True)
    ledger = fake / "celestia-devtools" / "src" / "celestia_devtools" / "vcs" / "wt_ledger.py"
    ledger.write_text("def build_owner_record(*_a, **_k):\n    raise RuntimeError('helper blew up')\n", encoding = "utf-8")
    done = _create(fake)
    assert done.returncode == 0, done.stderr
    assert "WARN owner marker skipped: helper blew up" in done.stderr
    assert not _marker(repo).exists()

def test_wt_new_main_dry_run_writes_no_marker(tmp_path: Path) -> None:
    # MUT:dry-run-writes — letting the marker run on --dry-run reddens this;
    # --dry-run must change nothing, so a tree that does not exist gets no record.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = True)
    environment = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "CELESTIA_DEVTOOLS_SRC", "WT_NEW_WORKSPACE")}
    environment.update({"WT_NEW_TEST_SEAM": "1", "WT_NEW_WORKSPACE": str(fake)})
    done = subprocess.run([sys.executable, str(fake / "_tools" / "wt_new.py"), "fixture-repo", "pinned", "--dry-run"], capture_output = True, text = True, encoding = "utf-8", errors = "replace", env = environment, timeout = 120)
    assert done.returncode == 0, done.stderr
    assert "DRY-RUN" in done.stdout
    assert not (fake / "_worktree").exists() or not any((fake / "_worktree").iterdir())
    assert not _marker(repo).exists()
    # The helper here is unreachable, so any call to mark_owner() would leave a
    # WARN behind even though a dry run creates nothing. Its absence is the
    # evidence that the wrapper was never entered.
    assert "owner marker" not in done.stderr

def test_workspace_seam_is_ignored_without_the_test_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:seam-ungated — honouring WT_NEW_WORKSPACE in a production run reddens
    # this: a stray variable must not redirect where worktrees are created.
    mirror = Path(__file__).resolve().parents[1] / "_tools" / "wt_new.py"
    isolated = tmp_path / "elsewhere" / "_tools"
    isolated.mkdir(parents = True)
    (isolated / "wt_new.py").write_bytes(mirror.read_bytes())
    spec = importlib.util.spec_from_file_location("wt_new_for_seam", isolated / "wt_new.py")
    module = importlib.util.module_from_spec(spec)
    # Environment set BEFORE exec: the module resolves WORKSPACE at import time,
    # so setting it afterwards would test nothing.
    monkeypatch.delenv("WT_NEW_TEST_SEAM", raising = False)
    monkeypatch.setenv("WT_NEW_WORKSPACE", str(tmp_path / "elsewhere"))
    spec.loader.exec_module(module)
    assert str(module.WORKSPACE) == "/mnt/codespace"
