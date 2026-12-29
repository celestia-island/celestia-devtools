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
import subprocess
import sys
import types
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
    # MUT:partial-note-dropped — dropping the note reddens this. The primary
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

# ---------------------------------------------------------- B1: reused paths
# `_worktree/<repo>/<slug>` is a fixed path and slugs are reused, so a surviving
# copy of an old record sits exactly where the next tree will be created. The
# guard is the admin-directory stamp, because the inode is not usable here:
# a 60-cycle mkdir/rmdir probe at one path returned the same inode 60 times.
def test_reused_path_does_not_inherit_the_previous_owner(repo: Path, tmp_path: Path) -> None:
    # MUT:identity-ignored — comparing only the path reddens this: tree B would
    # read back A's label, a confident wrong answer rather than none.
    lane = tmp_path / "reuse-lane"
    lane.mkdir()
    target = lane / "same-slug"
    _git(repo, "worktree", "add", "-q", "-b", "slot-a", str(target))
    wt_ledger.write_owner(target, wt_ledger.build_owner_record("celestia-devtools", "same-slug", target, label = "OWNER-A"))
    assert wt_ledger.read_owner(target)["record"]["owner"]["label"] == "OWNER-A"
    assert _git(repo, "worktree", "remove", "--force", str(target)) == ""
    _git(repo, "branch", "-D", "slot-a")
    _git(repo, "worktree", "add", "-q", "-b", "slot-b", str(target))
    assert wt_ledger.read_owner(target)["present"] is False

def test_guard_holds_when_the_reused_path_keeps_its_inode(worktree: Path) -> None:
    # MUT:stamp-ignored — comparing (st_dev, st_ino) instead of the admin-dir
    # stamp reddens this. Measured on this file system: rebuilding a path with
    # mkdir/rmdir returns THE SAME inode every time (60/60 in a standalone
    # probe), so an inode-based guard lets the next tree inherit the record.
    # The fixture below therefore keeps the inode identical on purpose: A's
    # record and B's are built for different trees while `st_ino` agrees.
    record_a = wt_ledger.build_owner_record("celestia-devtools", "owner-fixture", worktree, label = "OWNER-A")
    record_a["worktree"]["gitdir_mtime_ns"] = 1
    record_a["worktree"]["gitdir_ctime_ns"] = 1
    record_b = wt_ledger.build_owner_record("celestia-devtools", "owner-fixture", worktree, label = "OWNER-B")
    assert record_a["worktree"]["st_ino"] == record_b["worktree"]["st_ino"]
    assert record_a["worktree"]["st_dev"] == record_b["worktree"]["st_dev"]
    assert record_a["worktree"]["gitdir_mtime_ns"] != record_b["worktree"]["gitdir_mtime_ns"]
    assert wt_ledger.identity_matches(record_a, worktree) is False

def test_identity_matches_accepts_the_same_tree(worktree: Path) -> None:
    # MUT:stamp-always-false — a guard that never matches reddens this: the
    # record written for a tree must be accepted for that same tree.
    record = wt_ledger.build_owner_record("celestia-devtools", "owner-fixture", worktree, label = "A")
    assert wt_ledger.identity_matches(record, worktree) is True

def test_identity_mismatch_is_reported_in_notes(repo: Path, tmp_path: Path) -> None:
    # MUT:identity-note-swallowed — a silent rejection is indistinguishable from
    # "record never existed"; the notes are what PR-2's redline prints.
    lane = tmp_path / "reuse-lane-notes"
    lane.mkdir()
    target = lane / "same-slug"
    _git(repo, "worktree", "add", "-q", "-b", "slot-n", str(target))
    record = wt_ledger.build_owner_record("celestia-devtools", "same-slug", target, label = "A")
    record["worktree"]["gitdir_mtime_ns"] = record["worktree"]["gitdir_mtime_ns"] + 1
    wt_ledger.write_owner(target, record)
    result = wt_ledger.read_owner(target)
    assert result["present"] is False
    assert any("identity-mismatch" in note for note in result["notes"])

def test_a_moved_tree_reads_as_unrecorded(repo: Path, tmp_path: Path) -> None:
    # MUT:move-loss-silent — treating a moved tree as if its record still
    # applied reddens this. `git worktree move` rewrites the admin dir's gitdir
    # pointer, so the stamp no longer matches: the tree loses its own record
    # (fail-closed: nobody inherits the name) and PR-2's redline sees
    # "unrecorded" rather than a claim it cannot verify.
    lane = tmp_path / "move-lane"
    lane.mkdir()
    target = lane / "before-move"
    _git(repo, "worktree", "add", "-q", "-b", "slot-move", str(target))
    wt_ledger.write_owner(target, wt_ledger.build_owner_record("celestia-devtools", "before-move", target, label = "A"))
    pointer_before = wt_ledger.worktree_stamp(target)
    moved = lane / "after-move"
    assert _git(target, "worktree", "move", str(target), str(moved)) == ""
    pointer_after = wt_ledger.worktree_stamp(moved)
    assert pointer_before != pointer_after, "the gitdir pointer must be rewritten by the move"
    assert wt_ledger.read_owner(moved)["present"] is False

# ------------------------------------------------------- B2: spelling parity
def test_non_canonical_spelling_written_is_read_back_canonical(repo: Path, tmp_path: Path) -> None:
    # MUT:write-side-spelling — storing the caller's spelling while reading by
    # realpath reddens this: the record is written through a `..` detour.
    lane = tmp_path / "spell-lane"
    lane.mkdir()
    target = lane / "spell-fixture"
    _git(repo, "worktree", "add", "-q", "-b", "slot-spell", str(target))
    detour = lane / "spell-fixture" / ".." / "spell-fixture"
    assert os.path.isdir(detour)
    written = wt_ledger.write_owner(detour, wt_ledger.build_owner_record("celestia-devtools", "spell-fixture", detour, label = "A"))
    assert written["primary"] is not None
    payload = json.loads(Path(written["primary"]).read_text(encoding = "utf-8"))
    assert payload["worktree_realpath"] == os.path.realpath(str(target))
    assert wt_ledger.read_owner(target)["present"] is True

# ------------------------------------------------- the call site in wt_new.py
# The tests above drive the helper directly. The ones below drive the REAL
# `celestia-devtools/_tools/wt_new.py` as a subprocess: without them, deleting
# the `mark_owner(...)` line from `main()` would leave every one of them green,
# because the helper is only reachable through that line.
def _fixture_workspace(tmp_path: Path, *, mirror_helper: bool, real_link: bool = False, lockfile: bool = False) -> tuple[Path, Path]:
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

    if real_link:
        shutil.copyfile(Path(__file__).resolve().parents[1] / "_tools" / "wt_link.py", fake / "_tools" / "wt_link.py")
    else:
        # Most tests only need the post-create step, so wt_link is stubbed here.
        # The cross-CLI seam tests pass real_link=True and drive the real script
        # (its own legacy verify wants a /mnt/work/codespace shape, so the stub
        # would silently ignore the --private/--require-real-node-modules argv).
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
    if lockfile:
        (seed / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding = "utf-8")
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

def _write_fake_pnpm(path: Path, *, log: Path | None = None, create_node_modules: bool = True, fail: bool = False) -> Path:
    lines = ["#!/bin/sh"]
    if log is not None:
        lines.append(f"printf '%s|%s\\n' \"$PWD\" \"$*\" >> '{log}'")
    if fail:
        lines += ["echo 'fake pnpm install refused' >&2", "exit 7"]
    else:
        if create_node_modules:
            lines.append("mkdir -p node_modules || exit 9")
        lines.append("exit 0")
    path.write_text("\n".join(lines) + "\n", encoding = "utf-8")
    path.chmod(0o755)
    return path

def _create(fake: Path, extra_env: dict[str, str] | None = None, script: str | None = None, extra_args: list[str] | None = None) -> subprocess.CompletedProcess:
    """Run the real script with a child environment that carries no PYTHONPATH.

    The child gets a fresh environment (PYTHONPATH / CELESTIA_DEVTOOLS_SRC /
    WT_NEW_WORKSPACE removed) and then exactly two keys are put back:
    ``WT_NEW_TEST_SEAM=1`` (the opt-in the script requires before it will honour
    a workspace override) and ``WT_NEW_WORKSPACE`` pointing at the fixture.
    """
    environment = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "CELESTIA_DEVTOOLS_SRC", "WT_NEW_WORKSPACE")}
    environment["WT_NEW_TEST_SEAM"] = "1"
    environment["WT_NEW_WORKSPACE"] = str(fake)
    environment.update(extra_env or {})
    target = str(fake / "_tools" / "wt_new.py") if script is None else script
    argv = [sys.executable, target, "fixture-repo", "pinned", *(extra_args or [])]
    return subprocess.run(argv, capture_output = True, text = True, encoding = "utf-8", errors = "replace", env = environment, timeout = 300)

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
    tree = fake / "_worktree" / "fixture-repo" / "pinned"
    stats = os.stat(str(tree))
    assert payload["worktree_realpath"] == os.path.realpath(str(tree))
    assert (payload["worktree"]["st_dev"], payload["worktree"]["st_ino"]) == (stats.st_dev, stats.st_ino)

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

def test_env_source_wins_over_the_sibling_layout(tmp_path: Path) -> None:
    # MUT:candidate-order-swapped — trying the layouts before
    # $CELESTIA_DEVTOOLS_SRC reddens this. The alternative checkout carries a
    # copy of the real helper whose build_owner_record labels every record with
    # a sentinel, so the record itself says which source was loaded.
    fake = tmp_path / "fake"
    sibling = fake / "celestia-devtools" / "src"
    alternative = tmp_path / "alternative-src"
    shutil.copytree(DEVTOOLS_SRC / "celestia_devtools", sibling / "celestia_devtools", dirs_exist_ok = True, ignore = shutil.ignore_patterns("__pycache__"))
    shutil.copytree(DEVTOOLS_SRC / "celestia_devtools", alternative / "celestia_devtools", dirs_exist_ok = True, ignore = shutil.ignore_patterns("__pycache__"))
    ledger = alternative / "celestia_devtools" / "vcs" / "wt_ledger.py"
    text = ledger.read_text(encoding = "utf-8")
    text = text.replace("def build_owner_record(", "def _real_build_owner_record(", 1)
    text+= ("\n\ndef build_owner_record(*args, **kwargs):\n" "    record = _real_build_owner_record(*args, **kwargs)\n" "    record['owner']['label'] = 'FROM-ENV-SOURCE'\n" "    return record\n")
    ledger.write_text(text, encoding = "utf-8")
    script = fake / "_tools" / "wt_new.py"
    script.parent.mkdir(parents = True)
    mirror = Path(__file__).resolve().parents[1] / "_tools" / "wt_new.py"
    script.write_bytes(mirror.read_bytes())
    environment = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "WT_NEW_TEST_SEAM")}
    environment["CELESTIA_DEVTOOLS_SRC"] = str(alternative)
    done = subprocess.run([sys.executable, "-c", "import importlib.util, pathlib, sys\n" "spec = importlib.util.spec_from_file_location('wt_new_probe', sys.argv[1])\n" "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)\n" "ledger = module._load_ledger(module._devtools_src())\n" "print(ledger.build_owner_record('r', 's', sys.argv[2])['owner']['label'])\n", str(script), str(alternative / "celestia_devtools")], capture_output = True, text = True, encoding = "utf-8", errors = "replace", env = environment, timeout = 120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "FROM-ENV-SOURCE", done.stdout + done.stderr

def test_wt_new_main_survives_a_write_failure_at_run_time(tmp_path: Path) -> None:
    # MUT:runtime-write-failure-fatal — a helper that imports fine and then
    # raises inside write_owner() must still leave rc=0 and a WARN. This is the
    # runtime leg; a module that raises on import is a different failure.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = True)
    ledger = fake / "celestia-devtools" / "src" / "celestia_devtools" / "vcs" / "wt_ledger.py"
    text = ledger.read_text(encoding = "utf-8")
    text = text.replace("def write_owner(", "def _original_write_owner(", 1)
    text += "\n\ndef write_owner(*args, **kwargs):\n    raise PermissionError('run-time write refused')\n"
    ledger.write_text(text, encoding = "utf-8")
    done = _create(fake)
    assert done.returncode == 0, done.stderr
    assert "WARN owner marker skipped: run-time write refused" in done.stderr
    assert not _marker(repo).exists()

def test_wt_new_main_reports_a_partial_write_as_a_warning(tmp_path: Path) -> None:
    # MUT:partial-warn-swallowed — printing nothing when the surviving copy
    # fails reddens this. B7: the primary exists, so the message must not say
    # "not written".
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = True)
    ledger = fake / "celestia-devtools" / "src" / "celestia_devtools" / "vcs" / "wt_ledger.py"
    text = ledger.read_text(encoding = "utf-8")
    text = text.replace("def write_owner(", "def _original_write_owner(", 1)
    text+= ("\n\ndef write_owner(*args, **kwargs):\n" "    written = _original_write_owner(*args, **kwargs)\n" "    if written.get('primary'):\n" "        written['fallback'] = None\n" "        written['notes'].append('owner record written, surviving copy failed: simulated')\n" "    return written\n")
    ledger.write_text(text, encoding = "utf-8")
    done = _create(fake)
    assert done.returncode == 0, done.stderr
    assert _marker(repo).is_file()
    assert "surviving copy failed" in done.stderr
    assert "not written" not in done.stderr

def test_wt_new_main_records_owner_and_claim_flags(tmp_path: Path) -> None:
    # MUT:owner-flag-dropped — ignoring --owner reddens this (the record would
    # name the session instead); MUT:claim-flag-dropped does the same for --claim.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = True)
    done = _create(fake, extra_args = ["--owner", "alice", "--claim", "celestia-devtools:wt-guard"])
    assert done.returncode == 0, done.stderr
    payload = json.loads(_marker(repo).read_text(encoding = "utf-8"))
    assert payload["owner"]["label"] == "alice"
    assert payload["owner"]["source"] == "--owner"
    assert payload["claim"] == {"repo": "celestia-devtools", "domain": "wt-guard"}

def test_default_creation_stamps_the_session_so_the_ownership_gate_can_fire(tmp_path: Path) -> None:
    # MUT:session-not-stamped - dropping the session from a record created
    # without --claim makes the recycle gate's (iv) check unreachable for every
    # tree this script makes; this test drives the REAL script and reads the
    # marker back, so an injected-identity unit test cannot stand in for it.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = True)
    session = "6f0d6d0a-0000-4000-8000-00000000cafe"
    done = _create(fake, extra_env = {"DSH_SESSION_ID": session})
    assert done.returncode == 0, done.stderr
    payload = json.loads(_marker(repo).read_text(encoding = "utf-8"))
    assert payload["claim"] == {"repo": None, "domain": None}, "no --claim was passed"
    assert payload["owner"]["session_id"] == session, "the session must survive without a claim"

def test_mark_owner_propagates_keyboard_interrupt(worktree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:interrupt-swallowed — letting the broad handler eat KeyboardInterrupt
    # reddens this: an interactive stop must not be turned into a WARN.
    spec = importlib.util.spec_from_file_location("wt_new_interrupt", Path(__file__).resolve().parents[1] / "_tools" / "wt_new.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_devtools_src", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))

    with pytest.raises(KeyboardInterrupt):
        module.mark_owner(worktree, "celestia-devtools", "owner-fixture", "tester")

def test_owner_record_path_ignores_a_foreign_gitdir_pointer(worktree: Path, tmp_path: Path) -> None:
    # MUT:gitdir-guard-dropped — matching on the directory name instead of the
    # gitdir back-pointer reddens this: another worktree's admin dir must not
    # answer for this one.
    common = wt_ledger.common_git_dir(worktree)
    other = tmp_path / "lane" / "other-tree"
    _git(worktree, "worktree", "add", "-q", "-b", "other-tree", str(other))
    assert wt_ledger.worktree_name(other) == "other-tree"
    (common / "worktrees" / "other-tree" / "gitdir").write_text(f"gitdir: {worktree}/.git\n", encoding = "utf-8")
    assert wt_ledger.worktree_name(other) is None

def test_two_lanes_with_the_same_slug_keep_separate_fallback_copies(repo: Path, tmp_path: Path) -> None:
    # MUT:fallback-key-by-slug — keying the surviving copy on the slug alone
    # reddens this: two review lanes routinely hold a directory of the same
    # name, and one record would silently overwrite the other's.
    first = tmp_path / "lane-one" / "same-slug"
    second = tmp_path / "lane-two" / "same-slug"
    _git(repo, "worktree", "add", "-q", "-b", "lane-one-slug", str(first))
    _git(repo, "worktree", "add", "-q", "-b", "lane-two-slug", str(second))
    assert wt_ledger.fallback_record_path(first) != wt_ledger.fallback_record_path(second), "the keys must be path-scoped"
    one = wt_ledger.write_owner(first, wt_ledger.build_owner_record("celestia-devtools", "same-slug", first, label = "OWNER-ONE"))
    two = wt_ledger.write_owner(second, wt_ledger.build_owner_record("celestia-devtools", "same-slug", second, label = "OWNER-TWO"))
    assert one["fallback"] != two["fallback"]
    assert json.loads(Path(one["fallback"]).read_text(encoding = "utf-8"))["owner"]["label"] == "OWNER-ONE"
    assert json.loads(Path(two["fallback"]).read_text(encoding = "utf-8"))["owner"]["label"] == "OWNER-TWO"

def test_mark_owner_warns_when_the_record_cannot_be_written(worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    # MUT:not-written-warn-dropped — removing that WARN line reddens this: a
    # helper that returns primary=None without raising must still be visible.
    spec = importlib.util.spec_from_file_location("wt_new_nowrite", Path(__file__).resolve().parents[1] / "_tools" / "wt_new.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_devtools_src", lambda: Path(__file__).resolve().parents[1] / "src")
    # The script loads the module by file path, so it is a separate object from
    # the imported one: patch the loader's copy, not the test's.
    stub = types.SimpleNamespace(build_owner_record = lambda *_a, **_k: {"schema": 1}, write_owner = lambda *_a, **_k: {"primary": None, "fallback": None, "errors": ["disk full"], "notes": []})
    monkeypatch.setattr(module, "_load_ledger", lambda _source: stub)
    module.mark_owner(worktree, "celestia-devtools", "owner-fixture", "tester")
    captured = capsys.readouterr()
    assert "owner marker not written: disk full" in captured.err

# ------------------------------------------------------------------ the trail
# The audit surface moved into this PR with its only caller, `redline()`. The
# gate's own tests live in `tests/test_wt_cleanup.py`; what stays here is the
# writer's contract - what a line may contain, how big it may be, and what it must
# refuse - because that contract is a property of the trail itself.
def test_audit_dir_is_created_0700_and_lines_0600(tmp_path: Path) -> None:
    # MUT:audit-dir-mode-dropped — creating the trail world-readable makes every
    # recorded removal readable by anyone who can reach /mnt/work.
    trail = wt_ledger.ensure_audit_dir(tmp_path / "trail")
    assert wt_ledger.file_mode(trail) == 0o700
    written = wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "stale-merged", "switches": []}, directory = trail)
    assert wt_ledger.file_mode(written) == 0o600

def test_an_existing_dir_with_the_wrong_mode_is_refused_not_chmodded(tmp_path: Path) -> None:
    # MUT:audit-dir-chmods — repairing the mode silently turns a visible leak
    # into an invisible one; MUT:audit-dir-mode-ignored writes into it anyway.
    loose = tmp_path / "loose"
    loose.mkdir()
    os.chmod(loose, 0o755)

    with pytest.raises(PermissionError) as refused:
        wt_ledger.ensure_audit_dir(loose)

    assert "refusing to write" in str(refused.value)
    assert wt_ledger.file_mode(loose) == 0o755

def test_an_oversized_line_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    # MUT:audit-truncates — a shortened object is still valid JSON, so a reader
    # could not tell a truncated record from a complete one.
    trail = wt_ledger.ensure_audit_dir(tmp_path / "trail")
    lowered = {**{"schema": 1, "phase": "pre", "reason": "stale-merged", "switches": []}, "path": "/x/" + ("y" * 4200)}

    with pytest.raises(ValueError) as refused:
        wt_ledger.audit_append(lowered, directory = trail)

    assert "over the" in str(refused.value)
    assert not list(trail.glob("recycle-*.jsonl"))
    assert wt_ledger.MAX_LINE_BYTES == 4096

def test_reason_and_switches_are_enumerated_sets(tmp_path: Path) -> None:
    # MUT:reason-free-text — prose in `reason` is exactly the channel a pasted
    # command line (and with it a token) would travel on; same for `switches`.
    trail = wt_ledger.ensure_audit_dir(tmp_path / "trail")

    with pytest.raises(ValueError):
        wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "because I said so", "switches": []}, directory = trail)

    with pytest.raises(ValueError):
        wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "stale-merged", "switches": ["--token", "<value>"]}, directory = trail)

    assert wt_ledger.REASON_CODES >= {"stale-merged", "batch-reclaim", "legacy-untagged-reclaim", "stale-detached"}
    assert wt_ledger.SWITCH_NAMES >= {"--force-owner", "--detach-ok", "--legacy-untagged=reclaim"}

def test_the_line_key_set_is_closed(tmp_path: Path) -> None:
    # MUT:cwd-recorded — the fields PR-1's review struck (`cli`, `cwd`, `host`)
    # are refused by name, so no caller can reintroduce them quietly.
    trail = wt_ledger.ensure_audit_dir(tmp_path / "trail")

    for extra in ("cli", "cwd", "host"):
        with pytest.raises(ValueError) as refused:
            wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "stale-merged", "switches": [], extra: "x"}, directory = trail)

        assert "unknown audit field" in str(refused.value)

def test_audit_line_fills_the_closed_set_and_nothing_else() -> None:
    # MUT:line-built-ad-hoc — a line assembled by hand drifts from the documented
    # shape; audit_line refuses anything the set does not name.
    line = wt_ledger.audit_line(tool = "wt_cleanup", phase = "pre", reason = "stale-merged", repo = "celestia-devtools", slug = "x", path = "/tmp/x", head = "0" * 40, branch = "b", switches = ["--dry-run"])
    assert set(line) == {"schema", "phase", "at", "unix", "tool", "session_id", "profile", "ppid", "uid", "repo", "slug", "path", "head", "branch", "reason", "switches", "snapshot", "result"}

    with pytest.raises(ValueError):
        wt_ledger.audit_line(tool = "wt_cleanup", phase = "pre", reason = "nope", switches = [])

@pytest.mark.parametrize(("text", "masked"), [("ghp_" + ("a" * 24), "<redacted:token>"), ("Authorization: Bearer abcdefghijklmnop", "Bearer <redacted:token>"), ("https://user:s3cr3t@example.com/x", "user:<<redacted:userinfo>@"), ("ops:hunter2@example.com", "<redacted:userinfo>@"), ("2001:db8::5", "<redacted:ip>"), ("fe80::1", "<redacted:ip>"), ("AKIA" + ("D" * 16), "<redacted:aws-key-id>"), ("password=hunter2", "password=<redacted:secret>"), ("192.0.2.9", "<redacted:ip>")])
def test_redact_masks_the_documented_shapes(text: str, masked: str) -> None:
    # MUT:redaction-not-applied — returning the value unchanged reddens every
    # case here; the module docstring states what it does NOT cover.
    assert masked in wt_ledger.redact(text)

def test_redact_leaves_a_plain_ssh_remote_and_paths_alone() -> None:
    # MUT:redaction-overreaches — masking `ssh://git@…` costs the trail the one
    # fact it records about a tree's origin and buys nothing.
    for text in ("ssh://git@github.com/celestia-island/celestia-devtools", "/mnt/codespace/_worktree/celestia-devtools/redline-pr2", "feat-redline-2"):
        assert wt_ledger.redact(text) == text

def test_a_snapshot_refuses_a_reason_outside_the_enumeration(tmp_path: Path) -> None:
    # MUT:snapshot-reason-free-text — the roster header is an audit artefact too.
    trail = wt_ledger.ensure_audit_dir(tmp_path / "trail")

    with pytest.raises(ValueError):
        wt_ledger.audit_snapshot("worktree /x\n", tool = "wt_cleanup", reason = "batch", directory = trail)

    path = wt_ledger.audit_snapshot("worktree /x\nHEAD 0\n\n", tool = "wt_cleanup", reason = "batch-reclaim", switches = ["--dry-run"], directory = trail)
    rows = [json.loads(row) for row in path.read_text(encoding = "utf-8").splitlines() if row.strip()]
    assert (rows[0]["kind"] == "snapshot") and (rows[0]["reason"] == "batch-reclaim")
    assert [row["i"] for row in rows[1:]] == [0, 1, 2]


def test_wt_new_fails_fast_when_the_private_gate_rejects(tmp_path: Path) -> None:
    # MUT:private-gate-failfast - the private flow replaced the old link step;
    # this is its fail-fast counterpart. Deleting the `verified.returncode`
    # branch in main() reddens this: create reports success while the worktree
    # and branch survive. The stub rejects `verify` with rc 4 (the same nonzero
    # shape the old lock-busy link step used), so the rollback is exercised.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = False)
    link = fake / "_tools" / "wt_link.py"
    link.write_text(
        "import sys\nmode = sys.argv[1] if len(sys.argv) > 1 else ''\n"
        "if mode == 'verify':\n    sys.exit(4)\n"
        "print('[wt-link-stub] OK' if mode == 'verify' else '[wt-link-stub] worktree')\n",
        encoding = "utf-8",
    )
    result = _create(fake)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "private 依赖门禁失败" in result.stderr
    assert not (fake / "_worktree" / "fixture-repo" / "pinned").exists(), "worktree residue"
    assert _git(repo, "branch", "--list", "pinned").strip() == "", "branch residue"

def test_wt_new_private_flow_verifies_through_the_real_wt_link_cli(tmp_path: Path) -> None:
    # MUT:private-verify-cli-wiring -- the stub-based test above ignores the
    # verify argv, so deleting "--private" from wt_new's verify_cmd stayed green;
    # this test runs the REAL wt_link.py: without --private its legacy verify
    # rejects the fixture path and wt_new exits 1 instead of 0.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = False, real_link = True, lockfile = True)
    log = tmp_path / "pnpm-calls.log"
    fake_pnpm = _write_fake_pnpm(tmp_path / "fake-pnpm", log = log)
    done = _create(fake, extra_env = {"WT_NEW_PNPM": str(fake_pnpm)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "private dependency view" in done.stdout
    assert "1 pnpm lock root(s)" in done.stdout
    tree = fake / "_worktree" / "fixture-repo" / "pinned"
    node_modules = tree / "node_modules"
    assert node_modules.is_dir() and not node_modules.is_symlink()
    calls = log.read_text(encoding = "utf-8").splitlines()
    assert len(calls) == 1 and calls[0].endswith("|install --frozen-lockfile --prefer-offline"), calls

def test_wt_new_strict_private_gate_refuses_a_lock_root_without_node_modules(tmp_path: Path) -> None:
    # MUT:private-require-real-node-modules -- dropping the strict flag from
    # wt_new's verify_cmd leaves this run at rc=0 (private verify only refuses
    # shared links); with the flag the real wt_link reports the missing lock-root
    # node_modules and wt_new rolls the worktree and branch back.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = False, real_link = True, lockfile = True)
    fake_pnpm = _write_fake_pnpm(tmp_path / "fake-pnpm", create_node_modules = False)
    done = _create(fake, extra_env = {"WT_NEW_PNPM": str(fake_pnpm)})
    assert done.returncode == 1, done.stdout + done.stderr
    assert "PRIVATE-NODE-MODULES-MISSING" in done.stderr
    assert "private 依赖门禁失败" in done.stderr
    assert not (fake / "_worktree" / "fixture-repo" / "pinned").exists(), "worktree residue"
    assert _git(repo, "branch", "--list", "pinned").strip() == "", "branch residue"

def test_wt_new_rolls_back_when_the_private_pnpm_install_fails(tmp_path: Path) -> None:
    # MUT:private-install-failure-rollback -- removing the "if not installed"
    # branch lets the run fall through to the verify failure message; this test
    # requires the install-failure text, so that mutation reddens it.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = False, real_link = True, lockfile = True)
    fake_pnpm = _write_fake_pnpm(tmp_path / "fake-pnpm", fail = True)
    done = _create(fake, extra_env = {"WT_NEW_PNPM": str(fake_pnpm)})
    assert done.returncode == 1, done.stdout + done.stderr
    assert "私有依赖安装失败" in done.stderr
    assert "rc 7" in done.stderr
    assert not (fake / "_worktree" / "fixture-repo" / "pinned").exists(), "worktree residue"
    assert _git(repo, "branch", "--list", "pinned").strip() == "", "branch residue"

def test_wt_new_skip_deps_is_an_explicit_install_opt_out(tmp_path: Path) -> None:
    # MUT:skip-deps-opt-out -- making the skip_deps branch unreachable runs the
    # fake pnpm and creates node_modules; this test requires no pnpm call and no
    # node_modules, and the private verify still accepts the tree.
    fake, repo = _fixture_workspace(tmp_path, mirror_helper = False, real_link = True, lockfile = True)
    log = tmp_path / "pnpm-calls.log"
    fake_pnpm = _write_fake_pnpm(tmp_path / "fake-pnpm", log = log)
    done = _create(fake, extra_env = {"WT_NEW_PNPM": str(fake_pnpm)}, extra_args = ["--skip-deps"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "skipped by --skip-deps" in done.stderr
    assert "private dependency view" in done.stdout
    tree = fake / "_worktree" / "fixture-repo" / "pinned"
    assert not (tree / "node_modules").exists()
    assert not log.exists(), "pnpm must not run when --skip-deps is passed"
