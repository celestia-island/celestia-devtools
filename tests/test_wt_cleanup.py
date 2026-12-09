"""Tests for the recycle gates (:func:`vcs.wt_cleanup.redline`) and the trail.

Three groups, each pinned separately so a failure names the layer:

* **the five checks** - claim, processes inside the tree, no record, another
  session, detached HEAD - one blocking case and one allowing case each;
* **the audit surface** - nine constraints from the PR-1 review (mode, byte
  ceiling, enumerations, no free text, redaction, fsync-before-remove, post
  results, roster first, blocked lines);
* **the call sites** - the batch sweep and the single-tree ``worktree-remove``
  command, which is what makes ``read_owner`` a *used* function rather than a
  library nobody calls.

Every fixture builds a throwaway git repository under ``tmp_path`` and passes
``-c core.hooksPath=`` (the shape ``test_wt_ledger`` uses), because this machine's
global ``core.hooksPath`` installs a commit-msg hook that refuses fixture commits.

Nothing here points at ``/mnt/work/wt-recycle-audit`` or at a real
``_worktree/<repo>/<slug>`` tree: the audit directory and the lane root are
``tmp_path`` paths handed in explicitly.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import pytest
from celestia_devtools.vcs import worktree, wt_cleanup, wt_ledger

DEVTOOLS_SRC = Path(__file__).resolve().parents[1] / "src"

#: The shipped scanner, captured at import: the autouse seam below replaces the
#: module global for the batch path, so a test reading that global late would
#: compare a stub with itself.
#: MUT:proc-refs-diverged - that is the mutation behind the reconciliation test
#: below; rename the capture and the test starts comparing the seam with itself.
SHIPPED_PROC_REFS = wt_cleanup.proc_refs

def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(repo), *args], check = False, capture_output = True, text = True, encoding = "utf-8", errors = "replace")

    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed in {repo}: {done.stderr}")

    return done.stdout.strip()

@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "main"
    root.mkdir()
    _git(root, "init", "-b", "master")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "tester")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "base.txt").write_text("base\n", encoding = "utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "base")
    return root

@pytest.fixture()
def lane(tmp_path: Path) -> Path:
    """The ``_worktree/<repo>/`` directory a tree is created inside."""
    path = tmp_path / "_worktree" / "celestia-devtools"
    path.mkdir(parents = True)
    return path

@pytest.fixture(autouse = True)
def _lane_scanner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the batch path use the same "nobody is in there" seam the gate tests use.

    ``/proc`` is real on this host, and pytest's own temporary directories from
    earlier rounds stay visible to it, so a real scan would report "in use" for
    reasons that have nothing to do with the fixture. The seam is the documented
    one (``proc_scanner``); ``test_proc_refs_agrees_with_the_container_lane`` is
    the test that drives the REAL scanner against a live file descriptor.
    """
    monkeypatch.setattr(wt_cleanup, "proc_refs", _no_procs)

@pytest.fixture()
def tree(repo: Path, lane: Path) -> Path:
    target = lane / "redline-fixture"
    _git(repo, "worktree", "add", "-q", "-b", "redline-fixture", str(target))
    return target

def _record(tree: Path, *, session: str | None = "session-a", label: str = "tester", claim: tuple[str, str] | None = None) -> dict:
    record = wt_ledger.build_owner_record("celestia-devtools", tree.name, tree, label = label, claim = claim)
    record["owner"]["session_id"] = session
    record["worktree"]["gitdir_mtime_ns"] = wt_ledger.worktree_stamp(tree)["gitdir_mtime_ns"]
    record["worktree"]["gitdir_ctime_ns"] = wt_ledger.worktree_stamp(tree)["gitdir_ctime_ns"]
    wt_ledger.write_owner(tree, record)
    return record

def _no_procs(_root):
    return set()

def _audit_lines(directory: Path) -> list[dict]:
    out: list[dict] = []

    for path in sorted(directory.glob("recycle-*.jsonl")):
        out.extend(json.loads(row) for row in path.read_text(encoding = "utf-8").splitlines() if row.strip())

    return out

# ------------------------------------------------------- gate (i): the claim

def test_a_held_claim_blocks_and_no_switch_overrides_it(tree: Path) -> None:
    # MUT:claim-gate-dropped - returning "pass" instead of this verdict leaves
    # the tree removable while its claim is live, and the batch test that checks
    # the tree survives turns red.
    _record(tree, claim = ("celestia-devtools", "redline-pr2"))

    def held(_repo, _domain):
        return {"held": True, "owner": "impl-redline-pr2", "hb_age_s": 12, "ttl_s": 7200, "repo": "celestia-devtools", "domain": "redline-pr2"}

    for switches in (wt_cleanup.switch_set(), wt_cleanup.switch_set(force_owner = True, detach_ok = True, legacy_untagged = "reclaim")):
        finding = wt_cleanup.redline(tree, session = "session-a", switches = switches, claim_reader = held, proc_scanner = _no_procs)
        assert finding.blocked is True
        assert finding.code == "claim-held"
        assert finding.remedy is None

def test_an_expired_claim_does_not_block(tree: Path) -> None:
    # MUT:claim-gate-always - treating every claim directory as held turns this
    # red; the lease arithmetic is the loaded claim.py's, not a second copy.
    _record(tree, claim = ("celestia-devtools", "redline-pr2"))
    finding = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert finding.blocked is False

def test_the_claim_lease_is_claim_py_not_a_second_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:ttl-semantics-copied - re-deriving ttl/heartbeat here (instead of
    # calling claim.py's is_stale) keeps this green on a real lock and red once
    # the fake lease says "stale", which is the drift this reconciliation pins.
    root = tmp_path / "locks"
    monkeypatch.setenv("CLAIM_ROOT", str(root))
    monkeypatch.setattr(wt_cleanup, "_CLAIM_CACHE", {})
    module = wt_cleanup.load_claim_module()
    directory = wt_cleanup.claim_directory("celestia-devtools", "ttl-fixture")
    assert str(directory).startswith(str(root)), "the lease must be looked up in $CLAIM_ROOT, not the module's frozen root"
    directory.mkdir(parents = True)
    (directory / "meta").write_text("owner=tester\ntoken=abc\nttl=2h\nttl_s=7200\nrepo=celestia-devtools\ndomain=ttl-fixture\n", encoding = "utf-8")
    (directory / "heartbeat").write_text("", encoding = "utf-8")
    state = wt_cleanup.claim_state("celestia-devtools", "ttl-fixture")
    assert module.meta_get(str(directory), "owner") == "tester"
    assert state["held"] is (not module.is_stale(str(directory)))
    assert state["ttl_s"] == module.ttl_s_of(str(directory))
    os.utime(directory / "heartbeat", (time.time() - 9000, time.time() - 9000))
    expired = wt_cleanup.claim_state("celestia-devtools", "ttl-fixture")
    assert expired["held"] is False
    assert module.is_stale(str(directory)) is True

def test_an_unreadable_claim_module_reads_as_held(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:claim-load-fail-open - falling through to "no claim" when the lease
    # cannot be read deletes trees during exactly the window nobody can check.
    _record(tree, claim = ("celestia-devtools", "redline-pr2"))
    monkeypatch.setattr(wt_cleanup, "_claim_sources", lambda: [])
    finding = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(force_owner = True), proc_scanner = _no_procs)
    assert finding.blocked is True
    assert finding.code == "claim-held"

# --------------------------------------------------- gate (ii): processes

def test_a_process_inside_the_tree_blocks_unless_forced(tree: Path) -> None:
    # MUT:proc-gate-dropped - a removal that ignores an open fd waits for
    # ENOENT mid-build; this test names the switch that overrides it.
    _record(tree)
    refs = {str(tree / "Cargo.toml")}
    blocked = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = lambda _root: refs)
    assert blocked.blocked is True
    assert blocked.code == "proc-in-use"
    assert blocked.remedy == "--force-owner"
    allowed = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(force_owner = True), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = lambda _root: refs)
    assert allowed.blocked is False

def test_an_unreadable_proc_blocks_unless_forced(tree: Path) -> None:
    # MUT:proc-unreadable-as-idle - treating None as "nobody is there" reddens
    # this; an unreadable process table is not evidence of absence.
    _record(tree)
    blocked = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = lambda _root: None)
    assert (blocked.blocked, blocked.code) == (True, "proc-unreadable")
    allowed = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(force_owner = True), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = lambda _root: None)
    assert (allowed.blocked, allowed.code) == (False, None)

def test_proc_refs_agrees_with_the_container_lane(tmp_path: Path) -> None:
    # MUT:proc-refs-diverged - the copy exists because the container lane must
    # not depend on devtools; this drives BOTH implementations over one live
    # open file (held by a child process, so the fd is not this process's own)
    # and fails if they ever answer differently.
    # /mnt/work, not pytest's tmp_path: the DSH tmp lane's /proc view is not
    # reliable for a child's fds (measured: the shipped scanner returned an
    # empty set for a live child under /mnt/work/dsh-tmp). The workspace's own
    # scan target -- target roots under /mnt/work -- is what the scanner is for.
    scratch = Path(os.environ.get("WT_CLEANUP_PROBE_ROOT", "/mnt/work"))
    held = Path(tempfile.mkdtemp(prefix = "wt-cleanup-proc-probe-", dir = scratch))
    probe = held / "held-open.txt"
    script = "import sys, time\nf = open(sys.argv[1], 'w')\ntime.sleep(300)"
    before = SHIPPED_PROC_REFS(held)
    process = subprocess.Popen([sys.executable, "-c", script, str(probe)])
    module = _container_lane()
    refs: set[str] | None = None
    holder: set[str] | None = None

    try:
        for _attempt in range(100):
            refs = SHIPPED_PROC_REFS(held)

            if refs:
                break

            time.sleep(0.1)

        if module is not None:
            holder = module._proc_refs(held)
    finally:
        process.terminate()
        process.wait(timeout = 30)
        shutil.rmtree(held, ignore_errors = True)

    assert before is not None, "/proc must be readable on this host"
    assert str(probe) not in before, "the file must not be reported before anything opens it"
    assert refs is not None
    assert str(probe) in refs, f"the shipped scanner missed a file a live process holds open: {sorted(refs)[:4]}"

    if module is None:
        pytest.skip("_tools/sandbox_run.py is not reachable from this checkout")

    assert holder is not None
    assert str(probe) in holder, "the container lane's copy disagrees: it missed the same file"

def _container_lane():
    """``_tools/sandbox_run.py`` as a module, or ``None`` when not on disk."""

    for candidate in (Path("/mnt/codespace/_tools/sandbox_run.py"), DEVTOOLS_SRC.parents[1] / "_tools" / "sandbox_run.py"):
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("celestia_sandbox_lane_probe", candidate)
            module = importlib.util.module_from_spec(spec)

            try:
                spec.loader.exec_module(module)
            except Exception:  # noqa: BLE001 - a lane that cannot import here is simply not comparable
                return None

            return module

    return None

# ----------------------------------------------------- gate (iii): no record

def test_a_tree_without_a_record_blocks_unless_legacy_reclaim(tree: Path) -> None:
    # MUT:legacy-gate-dropped - reclaiming unrecorded trees by default is the
    # 2026-12-08 shape: every tree created before the record existed disappears.
    strict = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(), proc_scanner = _no_procs)
    assert (strict.blocked, strict.code, strict.remedy) == (True, "unrecorded", "--legacy-untagged=reclaim")
    allowed = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), proc_scanner = _no_procs)
    assert allowed.blocked is False
    assert allowed.audited == "legacy-untagged-reclaim"

# ------------------------------------------------------- gate (iv): session

def test_another_session_blocks_unless_forced(tree: Path) -> None:
    # MUT:session-gate-dropped - deleting a tree another live session is working
    # in; the exact-equality comparison is what this pins.
    _record(tree, session = "session-b")
    strict = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert (strict.blocked, strict.code, strict.remedy) == (True, "session-mismatch", "--force-owner")
    forced = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(force_owner = True), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert forced.blocked is False

def test_the_session_comparison_is_exact_and_blanks_never_match(tree: Path) -> None:
    # MUT:session-prefix-match - a prefix/`startswith` comparison lets a
    # sibling session (`session-a2`) pass as `session-a`, which this turns red.
    _record(tree, session = "session-a")
    same = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert same.blocked is False
    longer = wt_cleanup.redline(tree, session = "session-a2", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert (longer.blocked, longer.code) == (True, "session-mismatch")
    blank = wt_cleanup.redline(tree, session = "", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert (blank.blocked, blank.code) == (True, "session-mismatch")

def test_a_record_without_a_session_is_not_anybodys(tree: Path) -> None:
    # MUT:blank-session-inherits - a record written before the session id
    # existed, or by a shell with none, must not read as "mine".
    _record(tree, session = None)
    finding = wt_cleanup.redline(tree, session = "", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert (finding.blocked, finding.code) == (True, "session-mismatch")

# ------------------------------------------------------- gate (v): detached

def test_a_detached_head_blocks_unless_detach_ok(repo: Path, lane: Path) -> None:
    # MUT:detach-gate-dropped - a review tree has no branch to re-create; the
    # switch is the only thing that should make it removable.
    target = lane / "detached-fixture"
    _git(repo, "worktree", "add", "-q", "--detach", str(target))
    _record(target)
    strict = wt_cleanup.redline(target, session = "session-a", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert (strict.blocked, strict.code, strict.remedy) == (True, "detached", "--detach-ok")
    allowed = wt_cleanup.redline(target, session = "session-a", switches = wt_cleanup.switch_set(detach_ok = True), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert allowed.blocked is False
    assert allowed.audited == "stale-detached"

def test_a_clean_recorded_tree_passes_every_gate(tree: Path) -> None:
    # MUT:gate-never-passes - a guard that always refuses is not fail-closed,
    # it is broken; this is the positive control for all five checks.
    _record(tree)
    finding = wt_cleanup.redline(tree, session = "session-a", switches = wt_cleanup.switch_set(), claim_reader = lambda _r, _d: {"held": False}, proc_scanner = _no_procs)
    assert finding.blocked is False
    assert finding.audited == "stale-merged"

# ------------------------------------------------- the nine audit constraints

def test_the_trail_directory_is_created_0700(tmp_path: Path) -> None:
    # MUT:audit-dir-mode-dropped - creating it 0755 makes every line readable
    # by anyone who can reach /mnt/work.
    created = wt_ledger.ensure_audit_dir(tmp_path / "trail")
    assert wt_ledger.file_mode(created) == 0o700
    assert wt_ledger.file_mode(wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "stale-merged", "switches": []}, directory = created)) == 0o600

def test_a_freshly_created_trail_is_never_chmod_ed_into_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:fresh-dir-chmods - the create branch used to chmod 0700 right after
    # mkdir, which contradicted "an existing non-0700 trail is refused, not
    # repaired" (measured, PR-2 R1 S2). With a umask that strips owner bits the
    # create must fail like any other non-0700 trail, not silently fix itself.
    calls: list[object] = []
    real_chmod = os.chmod

    def tracking_chmod(path, mode, *args, **kwargs):
        calls.append((str(path), mode))
        return real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", tracking_chmod)
    created = tmp_path / "fresh-trail"
    wt_ledger.ensure_audit_dir(created)
    assert wt_ledger.file_mode(created) == 0o700
    assert calls == [], f"the create path must not chmod anything: {calls}"
    # and the mode the create branch accepts comes from mkdir, so asking for a
    # path that already exists with another mode still goes through the refusal
    os.chmod(created, 0o750)

    try:
        wt_ledger.ensure_audit_dir(created)
    except PermissionError as exc:
        assert "refusing to write" in str(exc)
    else:
        raise AssertionError("an existing 0750 trail must be refused, not repaired")

def test_two_rosters_in_the_same_second_get_different_names(tmp_path: Path) -> None:
    # MUT:snapshot-name-second-granularity - a second-resolution + pid name made
    # the second batch of a selftest run hit O_EXCL and be refused as
    # "roster already exists" (measured, PR-2 R1 S2).
    trail = wt_ledger.ensure_audit_dir(tmp_path / "trail")
    first = wt_ledger.audit_snapshot("worktree /a\n", tool = "wt_cleanup", reason = "batch-reclaim", directory = trail)
    second = wt_ledger.audit_snapshot("worktree /b\n", tool = "wt_cleanup", reason = "batch-reclaim", directory = trail)
    assert first != second
    assert first.read_text(encoding = "utf-8") and second.read_text(encoding = "utf-8")

def test_an_existing_audit_dir_with_another_mode_is_refused_not_repaired(tmp_path: Path) -> None:
    # MUT:audit-dir-chmods - silently repairing somebody's 0755 trail hides the
    # leak; MUT:audit-dir-mode-ignored writes into it. Both redden this.
    loose = tmp_path / "loose"
    loose.mkdir(mode = 0o755)
    os.chmod(loose, 0o755)

    with pytest.raises(PermissionError) as refused:
        wt_ledger.ensure_audit_dir(loose)

    assert "refusing to write" in str(refused.value)
    assert wt_ledger.file_mode(loose) == 0o755

def test_a_line_over_the_byte_ceiling_is_refused_not_truncated(tmp_path: Path) -> None:
    # MUT:audit-truncates - a shortened line is still valid JSON, so a truncating
    # implementation writes a record a reader cannot tell from a complete one.
    directory = wt_ledger.ensure_audit_dir(tmp_path / "trail")
    payload = {"schema": 1, "phase": "pre", "reason": "stale-merged", "path": "/x/" + ("y" * 5000), "switches": []}

    with pytest.raises(ValueError) as refused:
        wt_ledger.audit_append(payload, directory = directory)

    assert "over the" in str(refused.value)
    assert not list(directory.glob("recycle-*.jsonl")), "a refused line must leave no file behind"
    assert wt_ledger.MAX_LINE_BYTES == 4096

def test_an_unknown_reason_code_is_refused(tmp_path: Path) -> None:
    # MUT:reason-free-text - accepting prose is how a pasted command line, and
    # with it a token, ends up in an append-only file.
    directory = wt_ledger.ensure_audit_dir(tmp_path / "trail")

    with pytest.raises(ValueError) as refused:
        wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "deleted because I said so", "switches": []}, directory = directory)

    assert "reason must be one of" in str(refused.value)
    assert "stale-merged" in wt_ledger.REASON_CODES

def test_a_switch_outside_the_whitelist_is_refused(tmp_path: Path) -> None:
    # MUT:switch-whitelist-dropped - `switches` is where a raw argv would go, and
    # a raw argv is how `--token …` leaks.
    directory = wt_ledger.ensure_audit_dir(tmp_path / "trail")

    with pytest.raises(ValueError) as refused:
        wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "stale-merged", "switches": ["--token", "abc"]}, directory = directory)

    assert "whitelist" in str(refused.value)

def test_a_field_outside_the_closed_key_set_is_refused(tmp_path: Path) -> None:
    # MUT:cwd-recorded - the removed fields (raw `cli`, `cwd`, `host`) are the
    # ones the PR-1 review struck; this pins the set that replaced them.
    directory = wt_ledger.ensure_audit_dir(tmp_path / "trail")

    for field in ("cli", "cwd", "host"):
        with pytest.raises(ValueError) as refused:
            wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "stale-merged", "switches": [], field: ["x"]}, directory = directory)

        assert "unknown audit field" in str(refused.value)

    assert {"cli", "cwd", "host"}.isdisjoint(wt_ledger.AUDIT_FIELDS)

def test_a_written_line_carries_only_the_closed_fields(tmp_path: Path, tree: Path) -> None:
    # MUT:line-shaped-ad-hoc - a line built by hand (rather than by audit_line)
    # drifts; this asserts the exact key set of a real line.
    directory = wt_ledger.ensure_audit_dir(tmp_path / "trail")
    line = wt_ledger.audit_line(tool = "wt_cleanup", phase = "pre", reason = "stale-merged", repo = "celestia-devtools", slug = tree.name, path = tree, head = "0" * 40, branch = "redline-fixture", switches = ["--dry-run"], snapshot = "snapshot.jsonl", result = None)
    assert set(line) <= wt_ledger.AUDIT_FIELDS
    assert {"at", "unix", "ppid", "uid", "tool", "phase", "session_id", "profile", "repo", "slug", "path", "head", "branch", "reason", "switches", "snapshot", "result", "schema"} == set(line)
    wt_ledger.audit_append(line, directory = directory)
    written = json.loads((directory / sorted(p.name for p in directory.glob("recycle-*.jsonl"))[0]).read_text(encoding = "utf-8").splitlines()[0])
    assert set(written) == set(line)
    assert ("cli" not in written) and ("cwd" not in written)

@pytest.mark.parametrize(("label", "secret", "shape"), [("bare github token", "ghp_" + ("a" * 24), "<redacted:token>"), ("token in a triple", "TOKEN=ghp_" + ("b" * 24), "<redacted:secret>"), ("bearer header", "Bearer abcdefghijklmnop", "Bearer <redacted:token>"), ("url userinfo", "https://user:s3cr3t@example.com/x", "user:<<redacted:userinfo>@"), ("scheme-less userinfo", "ops:hunter2@example.com", "<redacted:userinfo>@"), ("ipv6", "2001:db8::5", "<redacted:ip>"), ("ipv6 loopback", "fe80::1", "<redacted:ip>"), ("aws key id", "AKIA" + ("C" * 16), "<redacted:aws-key-id>"), ("password assignment", "password=hunter2", "password=<redacted:secret>"), ("ipv4", "192.0.2.7", "<redacted:ip>")])
def test_redact_masks_each_credential_shape(label: str, secret: str, shape: str) -> None:
    # MUT:redaction-not-applied - returning the input unchanged turns all ten
    # cases red at once, which is what makes this a single-behaviour pin.
    assert shape in wt_ledger.redact(secret), label

def test_redact_leaves_paths_branches_and_ssh_remotes_alone() -> None:
    # MUT:redaction-overreaches - a masker that eats `ssh://git@…` or a path
    # would make the trail unreadable, and a reader would stop trusting it.
    for text in ("/mnt/codespace/_worktree/celestia-devtools/redline-pr2", "ssh://git@github.com/celestia-island/celestia-devtools", "feat-redline-1.2", "18:30:45"):
        assert wt_ledger.redact(text) == text

def test_the_pre_line_is_fsynced_before_the_removal(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:pre-before-fsync - returning from the write before fsync leaves a
    # removal whose record may never reach the disk; MUT:pre-after-remove - a
    # pre line written after the tree is gone cannot be attributed at all.
    order: list[str] = []
    real_fsync = os.fsync
    real_remove = wt_cleanup.remove_worktree

    def tracking_fsync(fd):
        order.append("fsync")
        return real_fsync(fd)

    def tracking_remove(*args, **kwargs):
        order.append("remove")
        return real_remove(*args, **kwargs)

    monkeypatch.setattr(wt_ledger.os, "fsync", tracking_fsync)
    monkeypatch.setattr(wt_cleanup, "remove_worktree", tracking_remove)
    audit = tmp_path / "trail"
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    os.utime(tree, (1_600_000_000, 1_600_000_000))
    result = wt_cleanup.run_cleanup(tree.parent.parent, plan, older_than_days = 7, dry_run = False, main_prefixes = (str(tree.parent.parent.parent) + "/",), switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    assert [item["label"] for item in result["removed"]] == ["celestia-devtools/redline-fixture"]
    assert not tree.exists()
    assert "remove" in order, "the removal did not go through remove_worktree"
    first_remove = order.index("remove")
    assert "fsync" in order[:first_remove], f"the fsync must precede the removal, saw {order}"
    assert [line["phase"] for line in _audit_lines(audit)] == ["pre", "post"]

def test_an_unwritable_audit_line_refuses_the_removal(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:audit-failure-warns - a removal that proceeds when its record cannot be
    # written is exactly the unattributable deletion the trail exists to stop.
    # The failure is injected at the WRITE, not at the directory mode: a 0755
    # trail is refused before the walk starts, so a mode-based fixture never
    # reaches the per-tree path this test is about (measured: that version stayed
    # green with the per-tree refusal turned into a silent `pass`).
    audit = tmp_path / "trail"

    def refuse(*_args, **_kwargs):
        raise PermissionError("refusing to write: injected")

    monkeypatch.setattr(wt_cleanup.wt_ledger, "audit_append", refuse)
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    os.utime(tree, (1_600_000_000, 1_600_000_000))
    result = wt_cleanup.run_cleanup(tree.parent.parent, plan, older_than_days = 7, dry_run = False, main_prefixes = (str(tree.parent.parent.parent) + "/",), switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    assert tree.exists(), "the tree must survive an audit failure"
    assert result["removed"] == []
    refusals = [item for item in result["skipped"] if item.get("reason") == "audit-refused"]
    assert refusals, f"an audit refusal must be reported as such: {result['skipped']}"
    assert "injected" in refusals[0]["detail"], "the report must say why, not just refuse"

def test_a_trail_directory_that_is_not_0700_stops_the_whole_batch(tree: Path, tmp_path: Path) -> None:
    # MUT:batch-audit-mode-ignored - the batch must not walk (and remove) when
    # the trail it is about to write into is world-readable.
    audit = tmp_path / "blocked-trail"
    audit.mkdir()
    os.chmod(audit, 0o755)
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    os.utime(tree, (1_600_000_000, 1_600_000_000))
    result = wt_cleanup.run_cleanup(tree.parent.parent, plan, older_than_days = 7, dry_run = False, main_prefixes = (str(tree.parent.parent.parent) + "/",), switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    assert tree.exists()
    assert result["removed"] == []
    # the pre-pass must have caught it: the snapshot write would also refuse, so
    # the two paths are told apart by the refusal text the pre-pass produces.
    assert any((item.get("detail") or "").startswith("trail: ") for item in result["skipped"]), result["skipped"]
    assert any("refusing to write" in (item.get("detail") or "") for item in result["skipped"]), result["skipped"]

def test_the_batch_roster_is_written_before_anything_is_removed(tree: Path, lane: Path, repo: Path, tmp_path: Path) -> None:
    # MUT:snapshot-skipped - a batch that walks without minting a roster leaves
    # the trail with lines and no "what was registered when this started" file,
    # which is the state the 2026-12-08 incident could not reconstruct.
    second = lane / "second-fixture"
    _git(repo, "worktree", "add", "-q", "-b", "second-fixture", str(second))
    audit = tmp_path / "trail"
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    first_tree = tree
    (first_tree / "x.txt").write_text("x\n", encoding = "utf-8")
    os.utime(first_tree, (1_600_000_000, 1_600_000_000))
    os.utime(second, (1_600_000_000, 1_600_000_000))
    main_prefixes = (str(tree.parent.parent.parent) + "/",)
    result = wt_cleanup.run_cleanup(lane.parent, plan, older_than_days = 7, dry_run = True, main_prefixes = main_prefixes, switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    assert result["snapshot"] is None, "a dry run writes no roster"
    applied = wt_cleanup.run_cleanup(lane.parent, plan, older_than_days = 7, dry_run = False, main_prefixes = main_prefixes, switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    roster = audit / applied["snapshot"]
    assert roster.is_file()
    raw = roster.read_text(encoding = "utf-8")
    assert raw.endswith("\n"), "the roster file must end with a newline, or the last entry is lost to splitlines"
    header = json.loads(raw.splitlines()[0])
    assert header["kind"] == "snapshot"
    assert header["reason"] == "batch-reclaim"
    assert header["restorable_by"].startswith("git worktree add")
    body = raw.splitlines()[1:]
    rows = [json.loads(row) for row in body if row.strip()]

    if not rows:
        raise AssertionError(f"roster body was empty; raw tail = {raw[-400:]!r}")

    assert any(first_tree.name in row["line"] for row in rows), f"the roster must list the tree that was about to go: {rows[:4]}"
    assert [item["i"] for item in rows] == list(range(len(rows)))

def test_every_removal_gets_a_pre_line_and_a_post_result(tree: Path, tmp_path: Path) -> None:
    # MUT:post-line-dropped - without the post line a reader cannot tell a
    # completed removal from a crash between the line and the delete.
    audit = tmp_path / "trail"
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    os.utime(tree, (1_600_000_000, 1_600_000_000))
    wt_cleanup.run_cleanup(tree.parent.parent, plan, older_than_days = 7, dry_run = False, main_prefixes = (str(tree.parent.parent.parent) + "/",), switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    lines = _audit_lines(audit)
    phases = [line["phase"] for line in lines]
    assert phases == ["pre", "post"]
    assert lines[0]["result"] is None
    assert lines[1]["result"] == "removed"
    assert lines[0]["snapshot"] == lines[1]["snapshot"]

def test_a_blocked_tree_gets_a_blocked_line_and_survives(tree: Path, tmp_path: Path) -> None:
    # MUT:blocked-line-dropped - the trail would only show deletions, so "why was
    # this one kept" has no answer; MUT:blocked-removes-anyway is the worse one.
    audit = tmp_path / "trail"
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    os.utime(tree, (1_600_000_000, 1_600_000_000))
    result = wt_cleanup.run_cleanup(tree.parent.parent, plan, older_than_days = 7, dry_run = False, main_prefixes = (str(tree.parent.parent.parent) + "/",), switches = wt_cleanup.switch_set(), session = "session-a", audit = audit)
    assert tree.exists()
    assert result["removed"] == []
    blocked = _audit_lines(audit)
    assert [line["phase"] for line in blocked] == ["blocked"]
    assert blocked[0]["reason"] == "stale-merged"
    assert not (audit / "snapshot-x").exists()
    message = wt_cleanup.blocked_message(wt_cleanup.redline(tree, session = "", switches = wt_cleanup.switch_set(), proc_scanner = _no_procs), "celestia-devtools/redline-fixture")
    assert "--legacy-untagged=reclaim" in message

def test_a_held_claim_prints_the_owner_heartbeat_and_release_command(tmp_path: Path) -> None:
    # MUT:blocked-message-bare - printing only "blocked" is why an operator
    # reaches for a force flag next; the release guidance is the way out.
    finding = wt_cleanup.verdict(blocked = True, code = "claim-held", detail = {"repo": "celestia-devtools", "domain": "redline-pr2", "owner": "impl-redline-pr2", "hb_age_s": 90, "ttl_s": 7200})
    message = wt_cleanup.blocked_message(finding, "celestia-devtools/redline-fixture")
    assert "impl-redline-pr2" in message
    assert "90s ago" in message
    assert "7200s TTL" in message
    assert "claim.py release celestia-devtools redline-pr2 --token" in message
    assert "no switch overrides a live claim" in message

# ------------------------------------------------------- the two call sites

def test_the_gh_merged_pass_touches_only_the_tree_it_can_prove(tmp_path: Path) -> None:
    # MUT:gh-scope-widened - the original selftest asserted a four-tree
    # conjunction (the gh-merged tree goes AND the gh-none tree is held AND the
    # gh-unverifiable tree is held). The migration dropped it, and the R3
    # behaviour change ("a gh-known unmerged branch is stale material") makes the
    # middle leg change meaning - so all four are re-stated here under the new
    # semantics: gh-merged → tree gone, branch gone; gh-none → tree gone, branch
    # KEPT and the post line says so; gh-unverified → tree and branch both kept.
    repo, trees, kinds = _gh_scope_repo(tmp_path)
    audit = tmp_path / "trail"
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    verdicts = {"ghmerged": True, "ghnone": False, "gherr": None}
    result = wt_cleanup.run_cleanup(trees["base"], plan, older_than_days = 7, dry_run = False, main_prefixes = (str(tmp_path) + "/",), github_merged = True, gh_check = lambda _slug, branch: verdicts.get(branch.split("-", 1)[1], None), switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    removed = {item["label"]: item["detail"] for item in result["removed"]}
    assert set(removed) == {"celestia-devtools/ghmerged", "celestia-devtools/ghnone"}, result["skipped"]
    assert "branch-force-deleted" in removed["celestia-devtools/ghmerged"]
    assert "br-ghmerged" not in _git(repo, "branch", "--format=%(refname:short)").splitlines()
    assert "branch-kept" in removed["celestia-devtools/ghnone"], removed["celestia-devtools/ghnone"]
    assert "br-ghnone" in _git(repo, "branch", "--format=%(refname:short)").splitlines(), "an unmerged branch must survive"
    assert not (trees["lane"] / "ghmerged").exists()
    assert not (trees["lane"] / "ghnone").exists()
    assert (trees["lane"] / "gherr").exists(), "an unverifiable tree must be kept"
    assert "br-gherr" in _git(repo, "branch", "--format=%(refname:short)").splitlines()
    post = {line["slug"]: line["result"] for line in _audit_lines(audit) if line["phase"] == "post"}
    assert post["ghnone"] == "removed-with-branch-kept", post
    assert post["ghmerged"] == "removed", post
    assert "gherr" not in post, "a kept tree gets no post line"

def _gh_scope_repo(tmp_path: Path) -> tuple[Path, dict, dict]:
    """Three trees whose branches are gh-merged / gh-none / gh-unverifiable."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(origin)], check = True, capture_output = True)
    repo = tmp_path / "main"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "x")
    (repo / "a.txt").write_text("a\n", encoding = "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "remote", "add", "origin", "https://github.com/fake-org/fake-repo.git")
    _git(repo, "remote", "set-url", "--add", "--push", "origin", str(origin))
    _git(repo, "push", "-q", str(origin), "master")
    base = tmp_path / "_worktree"
    lane = base / "celestia-devtools"
    lane.mkdir(parents = True)

    for slug in ("ghmerged", "ghnone", "gherr"):
        tree = lane / slug
        _git(repo, "worktree", "add", "-q", "-b", f"br-{slug}", str(tree))
        (tree / "e.txt").write_text(f"{slug}\n", encoding = "utf-8")
        _git(tree, "add", "-A")
        _git(tree, "commit", "-q", "-m", slug)
        _git(repo, "checkout", "-q", "master")
        os.utime(tree, (1_600_000_000, 1_600_000_000))

    return repo, {"base": base, "lane": lane}, {}

def test_a_dry_run_never_removes_and_never_writes(tree: Path, tmp_path: Path) -> None:
    # MUT:dry-run-removes - report-only is what makes the gate observable before
    # anyone trusts it; MUT:dry-run-writes adds a line for something undone.
    audit = tmp_path / "trail"
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    os.utime(tree, (1_600_000_000, 1_600_000_000))
    result = wt_cleanup.run_cleanup(tree.parent.parent, plan, older_than_days = 7, dry_run = True, main_prefixes = (str(tree.parent.parent.parent) + "/",), switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    assert tree.exists()
    assert [item["label"] for item in result["removed"]] == ["celestia-devtools/redline-fixture"]
    assert not audit.exists()

def test_the_single_tree_lifecycle_gates_then_removes(tree: Path, tmp_path: Path) -> None:
    # MUT:lifecycle-skips-gate - the explicit entry point would become the
    # compliant-looking way around the gate; MUT:lifecycle-removes-on-refusal.
    audit = tmp_path / "trail"
    blocked = wt_cleanup.lifecycle(tree, switches = wt_cleanup.switch_set(), session = "session-a", audit = audit, proc_scanner = _no_procs)
    assert blocked["blocked"] is True
    assert tree.exists()
    assert blocked["audit"].startswith("recycle-")
    assert blocked["reason"] == "unrecorded", "the blocked line must name the check that refused"
    allowed = wt_cleanup.lifecycle(tree, switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    assert allowed["blocked"] is False
    assert allowed["outcome"] == "REMOVED"
    assert not tree.exists()
    lines = _audit_lines(audit)
    assert [line["phase"] for line in lines] == ["blocked", "pre", "post"]
    assert lines[0]["reason"] == "unrecorded"
    assert lines[1]["reason"] == "legacy-untagged-reclaim"
    assert lines[2]["result"] == "removed"

def test_a_blocked_line_records_the_check_not_the_removal_reason(tree: Path, tmp_path: Path) -> None:
    # MUT:blocked-reason-from-audited - writing `finding.audited` (which defaults
    # to "stale-merged" and is only overwritten by two of the five checks) landed
    # a session-mismatch refusal under "stale-merged" (measured, PR-2 R1). Every
    # check that can refuse is exercised here, so a default cannot hide.
    _record(tree, session = "session-b")
    audit = tmp_path / "trail"
    cases = [("session-mismatch", wt_cleanup.switch_set(), {"held": False}, _no_procs), ("proc-in-use", wt_cleanup.switch_set(legacy_untagged = "reclaim"), {"held": False}, lambda _root: {str(tree / "x")}), ("proc-unreadable", wt_cleanup.switch_set(legacy_untagged = "reclaim"), {"held": False}, lambda _root: None)]

    for code, switches, lease, scanner in cases:
        finding = wt_cleanup.redline(tree, session = "session-a", switches = switches, claim_reader = lambda _r, _d, state = lease: state, proc_scanner = scanner)
        assert finding.blocked is True, code
        assert wt_cleanup.blocked_reason_code(finding) == code

    held = wt_cleanup.verdict(blocked = True, code = "claim-held", detail = {"repo": "r", "domain": "d", "owner": "o"})
    assert wt_cleanup.blocked_reason_code(held) == "claim-held"
    assert set(wt_cleanup.BLOCKED_REASONS.values()) <= wt_ledger.REASON_CODES, "every refusal code must be an auditable reason"
    ledger = wt_cleanup.lifecycle(tree, switches = wt_cleanup.switch_set(force_owner = True), session = "session-a", audit = audit, proc_scanner = _no_procs)
    assert ledger["blocked"] is False

def test_a_single_tree_blocked_line_says_which_check(tree: Path, tmp_path: Path) -> None:
    # MUT:blocked-reason-from-audited (same mutation): driven end to end through
    # the command-less lifecycle path, so the assertion is on the file, not on a
    # return value.
    _record(tree, session = "session-b")
    audit = tmp_path / "trail"
    report = wt_cleanup.lifecycle(tree, switches = wt_cleanup.switch_set(), session = "session-a", audit = audit, proc_scanner = _no_procs)
    assert report["blocked"] is True
    lines = _audit_lines(audit)
    assert [line["phase"] for line in lines] == ["blocked"]
    assert lines[0]["reason"] == "session-mismatch", f"recorded {lines[0]['reason']!r}"

def test_the_main_checkout_being_unresolvable_still_closes_its_pre_line(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # MUT:pre-line-left-open - the branch that cannot find the main checkout
    # wrote a pre line and returned, leaving an open record no reader can close.
    audit = tmp_path / "trail"
    monkeypatch.setattr(wt_cleanup.wt_ledger, "common_git_dir", lambda _path: None)
    report = wt_cleanup.lifecycle(tree, switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit, proc_scanner = _no_procs)
    assert report["outcome"] == "FAILED"
    assert tree.exists(), "nothing may be removed when the main checkout is unknown"
    lines = _audit_lines(audit)
    assert [line["phase"] for line in lines] == ["pre", "post"]
    assert lines[1]["result"] == "failed"

def _branch_present(repo: Path, branch: str) -> bool:
    done = subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(repo), "rev-parse", "-q", "--verify", f"refs/heads/{branch}"], capture_output = True, text = True)
    return done.returncode == 0

def _three_state_repo(tmp_path: Path, mode: str) -> tuple[Path, Path, Path, str]:
    """A repo with an ``origin`` and one worktree whose branch is in ``mode``.

    ``merged``   - the branch is trunk itself (``-d`` succeeds).
    ``squash``   - the tip is off trunk, but its work landed on ``origin/master``.
    ``unmerged`` - the tip is off both; deleting it would lose commits.
    """
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(origin)], check = True, capture_output = True)
    repo = tmp_path / "main"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "x")
    (repo / "a.txt").write_text("a\n", encoding = "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    # a GitHub-shaped remote: it is what resolves `owner/repo` for the gh pass,
    # and the bare repo above cannot be reached by `gh pr list` anyway (this
    # fixture's callers either stub that check or skip the gh pass).
    _git(repo, "remote", "add", "origin", "https://github.com/fake-org/fake-repo.git")
    _git(repo, "remote", "set-url", "--add", "--push", "origin", str(origin))
    _git(repo, "push", "-q", str(origin), "master")
    lane = tmp_path / "_worktree" / "celestia-devtools"
    lane.mkdir(parents = True)
    tree = lane / "branch-fixture"
    _git(repo, "worktree", "add", "-q", "-b", "br-x", str(tree))
    kind = "merged"

    if mode == "squash":
        (tree / "e.txt").write_text("x\n", encoding = "utf-8")
        _git(tree, "add", "-A")
        _git(tree, "commit", "-q", "-m", "e")
        _git(repo, "checkout", "-q", "master")
        (repo / "c.txt").write_text("c\n", encoding = "utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "squash of br-x")
        _git(repo, "push", "-q", str(origin), "master")
        kind = "gh-merged"
    elif mode == "unmerged":
        (tree / "e.txt").write_text("x\n", encoding = "utf-8")
        _git(tree, "add", "-A")
        _git(tree, "commit", "-q", "-m", "e")
        _git(repo, "checkout", "-q", "-b", "other", "master")
        kind = "branch-gone"

    return repo, tree, (tree / "e.txt"), kind

def test_a_branch_whose_tip_is_on_the_remote_trunk_is_force_deleted(tmp_path: Path) -> None:
    # MUT:remote-trunk-ancestry-ignored - the safety invariant is "-D only on
    # gh-merged evidence OR a tip that is an ancestor of the remote trunk". The
    # second half had no test at all (measured, PR-2 R3 M4 survived): with a
    # local trunk that is behind the remote, `branch -d` refuses a tip that the
    # remote already contains, and dropping the ancestry check leaves the branch
    # behind while still reporting success.
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(origin)], capture_output = True)
    repo = tmp_path / "main"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "x")
    (repo / "a.txt").write_text("a\n", encoding = "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "master")
    lane = tmp_path / "_worktree" / "celestia-devtools"
    lane.mkdir(parents = True)
    tree = lane / "remote-fixture"
    _git(repo, "worktree", "add", "-q", "-b", "br-remote", str(tree))
    (tree / "e.txt").write_text("x\n", encoding = "utf-8")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "lands on the remote trunk")
    # the remote gets the commit and the local remote-tracking ref moves with it,
    # while the LOCAL trunk stays behind - exactly the "local trunk is stale"
    # shape the ancestry check exists for.
    _git(repo, "push", "-q", str(origin), "br-remote:master")
    _git(repo, "fetch", "-q", str(origin), "master:refs/remotes/origin/master")
    assert _git(repo, "rev-parse", "master") != _git(repo, "rev-parse", "origin/master"), "the fixture needs a stale local trunk"
    facts = wt_cleanup._worktree_facts(tree)
    outcome, detail = wt_cleanup.remove_worktree(tree, repo, "remote-fixture", "br-remote", "branch-gone", facts["head"], False)
    assert outcome == "REMOVED"
    assert _branch_present(repo, "br-remote") is False, "a tip the remote trunk contains must not be kept"
    assert "branch-force-deleted" in detail

def test_a_tip_the_remote_does_not_have_is_kept(tmp_path: Path) -> None:
    # MUT:remote-trunk-ancestry-always-true - the counterpart: making the ancestry
    # check answer "yes" unconditionally would force-delete an unmerged tip and
    # destroy work, so both directions are pinned here.
    repo, tree, _probe, kind = _three_state_repo(tmp_path, "unmerged")
    facts = wt_cleanup._worktree_facts(tree)
    outcome, detail = wt_cleanup.remove_worktree(tree, repo, "branch-fixture", "br-x", kind, facts["head"], False)
    assert outcome == "REMOVED"
    assert _branch_present(repo, "br-x") is True
    assert "branch-kept" in detail
    assert "branch-force-deleted" not in detail

def test_an_unmerged_branch_is_reported_as_kept_not_as_deleted(tmp_path: Path) -> None:
    # MUT:branch-kept-called-deleted - `git branch -d` refuses a tip that is not
    # on trunk, and the old tail recorded `branch-kept` in the detail while still
    # returning "removed", so the trail said the branch went with the tree
    # (measured, PR-2 R2 S1: branch present, result=removed).
    repo, tree, _probe, kind = _three_state_repo(tmp_path, "unmerged")
    facts = wt_cleanup._worktree_facts(tree)
    outcome, detail = wt_cleanup.remove_worktree(tree, repo, "branch-fixture", "br-x", kind, facts["head"], False)
    assert outcome == "REMOVED"
    assert _branch_present(repo, "br-x") is True, "the branch must really still be there"
    assert "deleted" not in detail, f"the detail must not claim a deletion that did not happen: {detail}"
    assert "branch-kept" in detail
    assert wt_cleanup.remove_result(outcome, detail) == "removed-with-branch-kept"

def test_a_squash_merged_branch_is_force_deleted_on_evidence(tmp_path: Path) -> None:
    # MUT:branch-kept-called-deleted (the deletion half): the tip is off trunk,
    # but its work is on origin/master - `-d` cannot see that, `-D` must be used
    # and the detail must say why.
    repo, tree, _probe, kind = _three_state_repo(tmp_path, "squash")
    facts = wt_cleanup._worktree_facts(tree)
    outcome, detail = wt_cleanup.remove_worktree(tree, repo, "branch-fixture", "br-x", kind, facts["head"], False)
    assert outcome == "REMOVED"
    assert _branch_present(repo, "br-x") is False
    assert "branch-force-deleted" in detail
    assert wt_cleanup.remove_result(outcome, detail) == "removed"

def test_a_branch_on_trunk_is_deleted_normally(tmp_path: Path) -> None:
    # MUT:branch-kept-called-deleted: the third state - nothing to force, `-d`
    # works, and `removed` (no suffix) is the honest result.
    repo, tree, _probe, kind = _three_state_repo(tmp_path, "merged")
    facts = wt_cleanup._worktree_facts(tree)
    outcome, detail = wt_cleanup.remove_worktree(tree, repo, "branch-fixture", "br-x", kind, facts["head"], False)
    assert outcome == "REMOVED"
    assert _branch_present(repo, "br-x") is False
    assert "branch-deleted" in detail
    assert wt_cleanup.remove_result(outcome, detail) == "removed"

def test_a_tree_whose_branch_never_existed_says_so(tmp_path: Path) -> None:
    # MUT:branch-kept-called-deleted (the third value): branch-gone trees used to
    # read as "branch-kept", which is a different fact from "there was no branch".
    repo, tree, _probe, _kind = _three_state_repo(tmp_path, "merged")
    facts = wt_cleanup._worktree_facts(tree)
    outcome, detail = wt_cleanup.remove_worktree(tree, repo, "branch-fixture", "no-such-branch", "branch-gone", facts["head"], False)
    assert outcome == "REMOVED"
    assert "branch-absent" in detail
    assert wt_cleanup.remove_result(outcome, detail) == "removed-without-branch"

def test_the_audit_post_line_carries_the_branch_verdict(tmp_path: Path) -> None:
    # MUT:branch-kept-called-deleted (end to end): the return value is not what a
    # reader sees - the post line is. It must name the branch outcome, and the
    # value must be one the ledger accepts. The kept-branch arm of that mapping
    # is `test_an_unmerged_branch_is_reported_as_kept_not_as_deleted`; this one
    # drives the whole batch path so the plumbing is proven too.
    repo, tree, _probe, _kind = _three_state_repo(tmp_path, "squash")
    audit = tmp_path / "trail"
    plan = tmp_path / "plan.md"
    plan.write_text("nothing here\n", encoding = "utf-8")
    os.utime(tree, (1_600_000_000, 1_600_000_000))
    result = wt_cleanup.run_cleanup(tree.parent.parent, plan, older_than_days = 7, dry_run = False, main_prefixes = (str(Path(repo).parent) + "/",), github_merged = True, gh_check = lambda _slug, _branch: True, switches = wt_cleanup.switch_set(legacy_untagged = "reclaim"), session = "session-a", audit = audit)
    assert [item["label"] for item in result["removed"]] == ["celestia-devtools/branch-fixture"], {k: result[k] for k in ("removed", "skipped")}
    post = [line for line in _audit_lines(audit) if line["phase"] == "post"]
    assert post and (post[0]["result"] in wt_ledger.RESULT_CODES), post
    assert post[0]["result"] == "removed", f"a force-deleted branch is a clean removal: {post[0]['result']}"
    assert _branch_present(repo, "br-x") is False

def test_worktree_remove_refuses_a_blocked_tree_and_says_why(tree: Path, lane: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    # MUT:worktree-remove-ungated - calling `git worktree remove --force`
    # straight from the command reddens this: the tree would be gone.
    audit = tmp_path / "trail"
    monkeypatch.setenv("WT_RECYCLE_AUDIT_DIR", str(audit))
    monkeypatch.setattr(sys, "argv", ["worktree-remove", "celestia-devtools", "redline-fixture"])
    registered = subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(tree), "rev-parse", "--git-common-dir"], capture_output = True, text = True).stdout.strip()
    monkeypatch.chdir(Path(registered).parent)
    monkeypatch.setattr(worktree, "_workspace_root", lambda: lane.parent.parent)
    assert worktree.main() == 3
    assert tree.exists()
    assert "--legacy-untagged=reclaim" in capsys.readouterr().err
    assert [line["phase"] for line in _audit_lines(audit)] == ["blocked"]

def test_worktree_remove_recycles_a_tree_that_passes_every_gate(tree: Path, lane: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    # MUT:worktree-remove-removes-never - the gate must not be a wall; the
    # compliant path has to actually recycle, or nobody will use it.
    audit = tmp_path / "trail"
    monkeypatch.setenv("WT_RECYCLE_AUDIT_DIR", str(audit))
    monkeypatch.setattr(sys, "argv", ["worktree-remove", "celestia-devtools", "redline-fixture", "--legacy-untagged=reclaim"])
    registered = subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(tree), "rev-parse", "--git-common-dir"], capture_output = True, text = True).stdout.strip()
    monkeypatch.chdir(Path(registered).parent)
    monkeypatch.setattr(worktree, "_workspace_root", lambda: lane.parent.parent)
    assert worktree.main() == 0
    assert not tree.exists()
    assert "removed worktree" in capsys.readouterr().out
    assert [line["phase"] for line in _audit_lines(audit)] == ["pre", "post"]
