"""Tests for vcs.wt_ledger — the worktree owner record and the recycle audit.

Each fixture builds a throwaway git repository under ``tmp_path`` and hands
 ``wt_ledger`` only paths inside it. The git calls pass ``-c core.hooksPath=``
 (the shape ``test_branch_sweep`` uses), so the org commit-msg hook installed as
 this machine's global ``core.hooksPath`` cannot reject the fixture commits.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
import pytest
from celestia_devtools.vcs import wt_ledger

#: Where this checkout's ``src`` lives — the directory the mirror script is
#: told to load the helper from in the call-site test below.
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
    # MUT:marker-into-working-tree — writing the record under the worktree root reddens this.
    before = _git(worktree, "status", "--porcelain")
    wt_ledger.write_owner(worktree, _write_record(worktree))
    after = _git(worktree, "status", "--porcelain")
    assert (before, after) == ("", "")
    listed = _git(worktree, "worktree", "list", "--porcelain")
    assert "wt-owner" not in listed

def test_no_record_for_a_tree_that_was_never_created(tmp_path: Path) -> None:
    # MUT:record-invented — fabricating a record for a path git never
    # registered reddens this. A worktree that does not exist has no admin
    # directory, so there is nothing to attribute.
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

def test_fallback_copy_survives_the_admin_dir(worktree: Path) -> None:
    # MUT:fallback-not-written — dropping the surviving copy reddens this; it
    # is the copy that would still name the owner after a removal deletes
    # <common>/worktrees/<slug>/.
    record = _write_record(worktree)
    written = wt_ledger.write_owner(worktree, record)
    assert written["fallback"] is not None
    fallback = Path(written["fallback"])
    common = wt_ledger.common_git_dir(worktree)
    slug = wt_ledger.worktree_name(worktree)
    primary = common / "worktrees" / slug / "wt-owner.json"
    primary.unlink()
    found = wt_ledger.read_owner(worktree)
    assert found["present"] is True
    assert found["source"] == "fallback"
    assert fallback.is_file()

def test_worktree_name_follows_the_gitdir_back_pointer(worktree: Path, tmp_path: Path) -> None:
    # MUT:slug-from-dirname — reading the slug from the directory name reddens
    # this after a `git worktree move` (the admin directory keeps its old name).
    common = wt_ledger.common_git_dir(worktree)
    moved = tmp_path / "lane" / "renamed-fixture"
    assert _git(worktree, "worktree", "move", str(worktree), str(moved)) == ""
    assert moved.is_dir()
    slug = wt_ledger.worktree_name(moved)
    assert slug == "owner-fixture"
    assert (common / "worktrees" / slug).is_dir()

def test_session_identity_is_whitelisted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:env-dumped-wholesale — recording all of os.environ reddens this.
    monkeypatch.setenv("GH_TOKEN", "ghp_" + ("A" * 20))
    monkeypatch.setenv("DSH_SESSION_ID", "session-probe")
    identity = wt_ledger.session_identity()
    assert identity["session_id"] == "session-probe"
    assert "GH_TOKEN" not in json.dumps(identity)
    assert "ghp_" not in json.dumps(identity)

def test_redact_masks_token_and_ip_literals() -> None:
    # MUT:redaction-not-applied — returning the input unchanged reddens this.
    text = "TOKEN=ghp_" + ("b" * 20) + " host 192.0.2.17 ok"
    masked = wt_ledger.redact(text)
    assert "ghp_" not in masked
    assert "192.0.2.17" not in masked
    assert "host" in masked

def test_audit_line_is_append_only_and_parseable(tmp_path: Path, worktree: Path) -> None:
    # MUT:audit-truncates — opening the trail for writing instead of appending
    # reddens this; so does writing several lines per call.
    directory = tmp_path / "audit"
    wt_ledger.ensure_audit_dir(directory)
    record = wt_ledger.audit_record(tool = "wt_cleanup", tool_path = "src/celestia_devtools/vcs/wt_cleanup.py", worktree = worktree, phase = "pre", reason = {"policy": "stale+merged"}, cli = ["--dry-run"])
    first = wt_ledger.audit_append(record, directory = directory)
    wt_ledger.audit_append({**record, "phase": "post", "result": "removed"}, directory = directory)
    lines = first.read_text(encoding = "utf-8").splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["phase"] for line in lines] == ["pre", "post"]
    assert json.loads(lines[0])["worktree"]["head"]

def test_audit_dir_and_file_modes(tmp_path: Path, worktree: Path) -> None:
    # MUT:audit-world-readable — dropping the 0700/0600 modes reddens this.
    directory = tmp_path / "audit-modes"
    wt_ledger.ensure_audit_dir(directory)
    path = wt_ledger.audit_append({"schema": 1, "phase": "blocked"}, directory = directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

def test_audit_payload_never_carries_a_credential_or_ip(tmp_path: Path, worktree: Path) -> None:
    # MUT:audit-skips-redaction — writing values verbatim reddens this.
    directory = tmp_path / "audit-redact"
    wt_ledger.ensure_audit_dir(directory)
    record = wt_ledger.audit_record(tool = "wt_cleanup", tool_path = "/x/wt_cleanup.py", worktree = worktree, phase = "pre", reason = {"note": "TOKEN=ghp_" + ("c" * 20) + " at 192.0.2.99"}, cli = ["--legacy-untagged=reclaim"])
    path = wt_ledger.audit_append(record, directory = directory)
    text = path.read_text(encoding = "utf-8")
    assert "ghp_" not in text
    assert "192.0.2.99" not in text
    assert json.loads(text)["reason"]["note"]

def test_audit_snapshot_keeps_the_whole_roster(tmp_path: Path, worktree: Path) -> None:
    # MUT:snapshot-only-candidates — snapshotting just the removal set reddens this.
    directory = tmp_path / "audit-snapshot"
    wt_ledger.ensure_audit_dir(directory)
    porcelain = _git(worktree, "worktree", "list", "--porcelain")
    path = wt_ledger.audit_snapshot(porcelain, tool = "wt_cleanup", reason = "batch", directory = directory)
    entries = [json.loads(line) for line in path.read_text(encoding = "utf-8").splitlines()]
    assert entries[0]["kind"] == "snapshot"
    body = [entry for entry in entries if "line" in entry]
    assert len(body) == len(porcelain.splitlines())
    assert any("branch refs/heads/owner-fixture" in entry["line"] for entry in body)

def test_claim_state_treats_an_expired_lock_as_free(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:claim-expiry-ignored — treating any lock directory as held reddens this.
    root = tmp_path / "locks"
    directory = root / "celestia-devtools__wt-guard"
    directory.mkdir(parents = True)
    (directory / "meta").write_text("owner=someone\nttl_s=2h\nrepo=celestia-devtools\ndomain=wt-guard\n", encoding = "utf-8")
    (directory / "heartbeat").write_text("", encoding = "utf-8")
    monkeypatch.setenv("CLAIM_ROOT", str(root))
    fresh = wt_ledger.claim_state("celestia-devtools", "wt-guard")
    assert fresh["held"] is True
    assert fresh["owner"] == "someone"
    os.utime(directory / "heartbeat", (0, 0))
    expired = wt_ledger.claim_state("celestia-devtools", "wt-guard")
    assert expired["held"] is False

# ------------------------------------------------- the call site in wt_new.py
# The tests above drive the helper directly. The two below drive the REAL
# `celestia-devtools/_tools/wt_new.py` as a subprocess: without them, deleting
# the `mark_owner(...)` line from `main()` would leave every one of them green,
# because the helper is only reachable through that line.
def _fixture_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """A workspace-shaped tree outside the real one: the script is the real
    file, at the depth ``main()`` uses to locate its sibling checkout.

    ``tmp_path/fake/celestia-devtools/_tools/wt_new.py`` + an empty
    ``.../celestia-devtools/src`` is control B; copying this checkout's ``src``
    there makes the helper importable, which is the positive wing.
    """
    fake = tmp_path / "fake"
    tools = fake / "celestia-devtools" / "_tools"
    tools.mkdir(parents = True)
    (fake / "celestia-devtools" / "src").mkdir(parents = True)
    (fake / "_tools").mkdir(parents = True)
    mirror = Path(__file__).resolve().parents[1] / "_tools" / "wt_new.py"
    (tools / "wt_new.py").write_bytes(mirror.read_bytes())
    # The real wt_link verifies links against /mnt/work/codespace/_worktree only,
    # so it is stubbed here: link verification has its own suite, and the step
    # this test is about is what happens after a successful create.
    stub = "import sys\nmode = sys.argv[1] if len(sys.argv) > 1 else ''\n"
    stub += "print('[wt-link-stub] OK' if mode == 'verify' else '[wt-link-stub] worktree')\n"
    (fake / "_tools" / "wt_link.py").write_text(stub, encoding = "utf-8")
    bare = tmp_path / "origin" / "repo.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "master", str(bare))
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

def _install_helper(fake: Path) -> None:
    """Put this checkout's ``celestia_devtools`` where the script looks first."""
    target = fake / "celestia-devtools" / "src" / "celestia_devtools"
    shutil.copytree(DEVTOOLS_SRC / "celestia_devtools", target, dirs_exist_ok = True, ignore = shutil.ignore_patterns("__pycache__"))

def _create(fake: Path, pythonpath: str) -> subprocess.CompletedProcess:
    script = fake / "celestia-devtools" / "_tools" / "wt_new.py"
    existing = os.environ.get("PYTHONPATH") or ""
    environment = {**os.environ, "WT_NEW_WORKSPACE": str(fake), "PYTHONPATH": os.pathsep.join([pythonpath, existing] if existing else [pythonpath])}
    return subprocess.run([sys.executable, str(script), "fixture-repo", "pinned"], capture_output = True, text = True, encoding = "utf-8", errors = "replace", env = environment, timeout = 300)

def test_wt_new_main_writes_the_owner_marker(tmp_path: Path) -> None:
    # MUT:call-site-dropped — removing the mark_owner() call from main()
    # reddens this (nothing else in the run can produce the record).
    fake, repo = _fixture_workspace(tmp_path)
    (fake / "celestia-devtools" / "src").mkdir(exist_ok = True)
    _install_helper(fake)
    done = _create(fake, str(DEVTOOLS_SRC))
    assert done.returncode == 0, done.stderr
    assert "WARN owner marker" not in done.stderr
    record = repo / ".git" / "worktrees" / "pinned" / "wt-owner.json"
    assert record.is_file()
    payload = json.loads(record.read_text(encoding = "utf-8"))
    assert payload["schema"] == 1
    assert payload["slug"] == "pinned"
    assert payload["repo"] == "fixture-repo"
    assert payload["worktree_realpath"] == os.path.realpath(str(fake / "_worktree" / "fixture-repo" / "pinned"))

def test_wt_new_main_warns_and_creates_anyway_without_the_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:marker-made-fatal — turning the marker failure into a non-zero exit
    # reddens this. Negative control for the test above: same command with the
    # helper made unreachable, so a WARN appears while the create still succeeds.
    fake, repo = _fixture_workspace(tmp_path)
    # Fail-closed "not there": an EMPTY directory on the path is exactly the
    # state in which the named location cannot answer for the module.
    empty_src = tmp_path / "empty-src"
    empty_src.mkdir()
    monkeypatch.setenv("CELESTIA_DEVTOOLS_SRC_BREAK", "")
    # The script asks for `$CELESTIA_DEVTOOLS_SRC` first; point it at a
    # directory that provably has no package in it.
    (empty_src / "celestia_devtools").mkdir()
    (empty_src / "celestia_devtools" / "__init__.py").write_text("", encoding = "utf-8")
    (empty_src / "celestia_devtools" / "vcs").mkdir()
    (empty_src / "celestia_devtools" / "vcs" / "__init__.py").write_text("", encoding = "utf-8")
    done = _create(fake, str(empty_src))
    assert done.returncode == 0, done.stderr
    assert "WARN owner marker" in done.stderr
    assert "✅ worktree ready" in done.stdout
    assert not (repo / ".git" / "worktrees" / "pinned" / "wt-owner.json").exists()
