"""Tests for the bootstrap stage machine: order, idempotency, loud pending."""

from __future__ import annotations
import builtins
import os
import shutil
import signal
import stat
import subprocess
from pathlib import Path
from celestia_devtools.deploy import bootstrap
from celestia_devtools.deploy import stages_more
from celestia_devtools.deploy.profile import (deploy_profile, front_section, host_section)
from types import SimpleNamespace
import pytest

def _profile(tmp_path: Path) -> deploy_profile:
    return deploy_profile(host = host_section(face = "chest", srv_base = str(tmp_path / "srv"), etc_base = str(tmp_path / "etc")), front = front_section(enabled = True, domain = "acme.example", email = "ops@acme.example"))

class _fake_pw:
    def __init__(self, uid, gid):
        self.pw_uid = uid
        self.pw_gid = gid

class _recorder:
    """Fake executor + injectable user database; records every command."""

    def __init__(self, users: set[str] | None = None):
        self.calls: list[list[str]] = []
        self.users = set(users or ())

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        name = cmd[0]

        if name == "useradd":
            self.users.add(cmd[-1])

        return subprocess.CompletedProcess(cmd, 0, "", "")

    def getpwnam(self, user):
        if user not in self.users:
            raise KeyError(user)

        return _fake_pw(os.getuid(), os.getgid())

def _ctx(prof, rec, **kw):
    ctx = bootstrap.stage_context(profile = prof, executor = rec, **kw)
    ctx.getpwnam = rec.getpwnam
    return ctx

class test_stage_machine:
    def test_pending_slice_stops_run_with_exit_2(self, tmp_path, capsys):
        rec = _recorder()
        code, results = bootstrap.run_stages(_ctx(_profile(tmp_path), rec, assume_root = True))
        assert code == 2
        by_name = {r.name: r for r in results}

        for landed in ("precheck", "account", "secrets"):
            assert by_name[landed].status in (bootstrap.OK, bootstrap.SKIPPED)

        assert by_name["database"].status == bootstrap.PENDING
        assert by_name["verify"].status == bootstrap.PENDING
        out = capsys.readouterr().out
        assert "不假装完成" in out
        assert ("D3" in out) and ("D4" in out)

    def test_failed_stage_exits_1_after_summary(self, tmp_path, capsys):
        prof = _profile(tmp_path)
        prof.host.face = "Bad Face!"  # invalid → precheck fails
        code, results = bootstrap.run_stages(_ctx(prof, _recorder(), assume_root = True))
        assert code == 1
        assert results[0].status == bootstrap.FAILED
        assert results[-1].name == "summary"  # operator still sees the picture

class test_account_stage:
    def test_first_run_creates_second_run_noop(self, tmp_path):
        rec = _recorder()
        ctx = _ctx(_profile(tmp_path), rec)
        first = bootstrap.stage_account(ctx)
        assert first.changed
        created = [c for c in rec.calls if c[0] in ("useradd", "install")]
        assert any(c[0] == "useradd" for c in created)
        assert (tmp_path / "srv" / "chest" / "data" / "uploads").exists()

        rec2 = _recorder(users = set(rec.users))
        second = bootstrap.stage_account(_ctx(_profile(tmp_path), rec2))
        assert not second.changed
        assert rec2.calls == [], "second run must be a pure no-op"

class test_secrets_stage:
    def test_generates_once_0600_and_never_prints(self, tmp_path, capsys):
        ctx = _ctx(_profile(tmp_path), _recorder())
        result = bootstrap.stage_secrets(ctx)
        assert (result.status == bootstrap.OK) and result.changed
        env = tmp_path / "etc" / "chest.env"
        mode = stat.S_IMODE(os.stat(env).st_mode)
        assert mode == 0o600
        text = env.read_text(encoding = "utf-8")
        assert ("JWT_SECRET=" in text) and ("SHITTIM_CHEST_ENCRYPTION_KEY=" in text)
        # the generated values must not leak into any output surface
        value = text.split("JWT_SECRET=")[1].splitlines()[0]
        assert value not in result.detail
        assert value not in capsys.readouterr().out

    def test_rerun_skips_and_preserves_content(self, tmp_path):
        prof = _profile(tmp_path)
        bootstrap.stage_secrets(_ctx(prof, _recorder()))
        before = (tmp_path / "etc" / "chest.env").read_text(encoding = "utf-8")
        second = bootstrap.stage_secrets(_ctx(prof, _recorder()))
        assert (second.status == bootstrap.SKIPPED) and not second.changed
        assert (tmp_path / "etc" / "chest.env").read_text(encoding = "utf-8") == before

    def test_world_readable_existing_file_is_refused(self, tmp_path):
        prof = _profile(tmp_path)
        env = tmp_path / "etc" / "chest.env"
        env.parent.mkdir(parents = True)
        env.write_text("JWT_SECRET=x\n", encoding = "utf-8")
        os.chmod(env, 0o644)
        result = bootstrap.stage_secrets(_ctx(prof, _recorder()))
        assert result.status == bootstrap.FAILED
        assert "refusing" in result.detail

class test_account_failure:
    def test_useradd_failure_is_a_clean_stage_failure(self, tmp_path):
        """R2-F1: a failed useradd must come back as a FAILED stage result,
        never escape as a KeyError from the later getpwnam."""
        rec = _recorder()

        def failing(cmd, **kw):
            rec.calls.append(list(cmd))

            if cmd[0] == "useradd":
                return SimpleNamespace(returncode = 1, stderr = "useradd: Permission denied")

            return SimpleNamespace(returncode = 0, stderr = "")

        ctx = _ctx(_profile(tmp_path), rec)
        ctx.executor = failing
        result = bootstrap.stage_account(ctx)
        assert result.status == bootstrap.FAILED
        assert ("useradd" in result.detail) and ("rc=1" in result.detail)

class test_dry_run:
    def test_dry_run_touches_nothing_but_records_plan(self, tmp_path, capsys):
        rec = _recorder()
        ctx = _ctx(_profile(tmp_path), rec, dry_run = True)
        code, results = bootstrap.run_stages(ctx)
        assert code == 2  # pending stages still loud in dry-run
        assert not (tmp_path / "etc").exists()
        assert not (tmp_path / "srv").exists()
        assert ctx.actions, "dry-run must still transcript the plan"
        dry = capsys.readouterr().out
        assert ("would write" in dry) or ("generated" in "".join(r.detail for r in results)) or ctx.actions

    def test_dry_run_passes_precheck_without_root(self, tmp_path):
        prof = _profile(tmp_path)
        ctx = bootstrap.stage_context(profile = prof, executor = _recorder(), assume_root = False, dry_run = True)
        ctx.getpwnam = _recorder().getpwnam
        result = bootstrap.stage_precheck(ctx)
        assert result.status == bootstrap.OK

class test_precheck:
    def test_non_root_without_dry_run_fails_loudly(self, tmp_path):
        if hasattr(os, "geteuid") and (os.geteuid() == 0):  # pragma: no cover
            pytest.skip("running as root; gate would pass")

        ctx = _ctx(_profile(tmp_path), _recorder(), assume_root = False)
        ctx.dry_run = False
        result = bootstrap.stage_precheck(ctx)
        assert result.status == bootstrap.FAILED
        assert "root" in result.detail

class test_stage_registry_contract:
    def test_every_stage_has_a_slice_and_an_order(self):
        assert tuple(bootstrap.STAGE_ORDER) == tuple(bootstrap.STAGE_SLICES)
        assert len(bootstrap.STAGE_ORDER) == 11

        # landed stages must be callable; pending ones must be None
        for name in bootstrap.STAGE_ORDER:
            fn = bootstrap.STAGES.get(name)

            if name in ("database", "artifact", "install", "migrate", "first-admin", "front", "verify"):
                assert fn is None, name
            else:
                assert callable(fn), name

class _nginx_failing_recorder(_recorder):
    """Records every command; `nginx -s reload` returns non-zero."""

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        rc = 1 if cmd[:2] == ["nginx", "-s"] else 0
        return subprocess.CompletedProcess(cmd, rc, "", "nginx: [emerg] something")

def _render(profile: deploy_profile) -> bytes:
    return stages_more._render_nginx(profile).encode("utf-8")

def _raise_on_alarm(signum, frame):
    raise TimeoutError("stage_front blocked — a non-regular file was read")

def _hand_managed(profile: deploy_profile) -> bytes:
    text = stages_more._render_nginx(profile)
    text = text.replace("  location / {", "  location /api/epay/ {\n    proxy_pass http://127.0.0.1:3011;\n  }\n\n  location / {")
    return text.encode("utf-8")

class test_stage_front_guard:
    """The front stage renders a bare `location /` block. A conf that already
    exists and differs from it may be hand-managed (payment routes,
    auth_request, extra locations) and must survive a re-run untouched — the
    2026-12-01 lesson, where a deploy helper rewrote a vhost it did not own.

    Comparison is byte-exact on purpose: read_text would normalise CRLF and
    raise on a non-UTF-8 comment. "Close enough" is how a clobber starts. One
    probe (`_front_probe`) decides for both the dry-run and the real run.
    """

    def _front_ctx(self, tmp_path, monkeypatch, rec = None):
        prof = _profile(tmp_path)  # front enabled, domain acme.example
        rec = rec or _recorder()
        monkeypatch.setattr(stages_more, "_which", lambda name, ctx: True)  # acme.sh "present"
        ctx = _ctx(prof, rec, assume_root = True)
        return ctx, rec

    def _conf_d(self, tmp_path, monkeypatch, content = None):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()

        if content is not None:
            (conf_d / "chest.conf").write_bytes(content)

        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        return conf_d / "chest.conf"

    def _dry(self, tmp_path, monkeypatch):
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        ctx.dry_run = True
        return ctx, rec

    def test_absent_conf_is_written_and_reloaded(self, tmp_path, monkeypatch):
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")  # conf.d does not exist yet
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.OK
        assert result.changed
        assert (tmp_path / "conf.d" / "chest.conf").read_bytes() == _render(ctx.profile)
        assert ["nginx", "-s", "reload"] in rec.calls

    def test_identical_conf_is_left_alone_but_still_reloaded(self, tmp_path, monkeypatch):
        target = self._conf_d(tmp_path, monkeypatch, _render(_profile(tmp_path)))
        os.utime(target, (0, 0))  # a rewrite would stamp "now"
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.OK
        assert not result.changed
        assert target.stat().st_mtime == 0  # untouched
        assert ["nginx", "-s", "reload"] in rec.calls  # out-of-band changes still load

    def test_symlink_to_identical_conf_is_kept(self, tmp_path, monkeypatch):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        real = tmp_path / "real.conf"
        real.write_bytes(_render(_profile(tmp_path)))
        os.symlink(real, conf_d / "chest.conf")
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.OK
        assert not result.changed
        assert (conf_d / "chest.conf").is_symlink()
        assert ["nginx", "-s", "reload"] in rec.calls

    def test_non_ascii_domain_is_idempotent(self, tmp_path, monkeypatch):
        prof = deploy_profile(host = host_section(face = "chest", srv_base = str(tmp_path / "srv"), etc_base = str(tmp_path / "etc")), front = front_section(enabled = True, domain = "münchen.example", email = "ops@münchen.example"))
        self._conf_d(tmp_path, monkeypatch, _render(prof))
        ctx, _ = self._front_ctx(tmp_path, monkeypatch)
        ctx.profile = prof
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.OK
        assert not result.changed  # utf-8 in, utf-8 compared: a latin-1 mutant would refuse this

    def test_differing_conf_is_refused_not_clobbered(self, tmp_path, monkeypatch):
        """The incident shape: a vhost with a hand-added payment location must
        come out byte-identical, nothing reloaded, and the result not claim a change."""
        hand = _hand_managed(_profile(tmp_path))
        target = self._conf_d(tmp_path, monkeypatch, hand)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.FAILED
        assert not result.changed
        assert "refusing to overwrite" in result.detail
        assert str(target) in result.detail
        # The message must not assert the file IS hand-managed: a port-only
        # change from an earlier run reads the same. And the way out must be
        # complete — clearing the domain alone fails profile validation.
        assert "if it came from an earlier deploy" in result.detail.lower()
        assert "front.enabled = false" in result.detail
        assert "front.domain" in result.detail
        assert target.read_bytes() == hand  # payment route intact
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_near_identical_conf_is_still_refused(self, tmp_path, monkeypatch):
        """Trailing newline, BOM, CRLF, and a non-UTF-8 comment are all 'not ours'."""
        render = _render(_profile(tmp_path))
        gbk = b"server { # \xd6\xa7\xb8\xb6\xc2\xb7\xd3\xc9\n"
        variants = {"trailing-newline": render + b"\n", "bom": b"\xef\xbb\xbf" + render, "crlf": render.replace(b"\n", b"\r\n"), "gbk-comment": render.replace(b"server {", gbk), "port-bump": render.replace(b":3000;", b":3001;"), "trailing-space": render[:-1] + b" "}

        for label, content in variants.items():
            shutil.rmtree(tmp_path / "conf.d", ignore_errors = True)
            target = self._conf_d(tmp_path, monkeypatch, content)
            ctx, rec = self._front_ctx(tmp_path, monkeypatch)
            result = stages_more.stage_front(ctx)
            assert result.status == bootstrap.FAILED, label
            assert target.read_bytes() == content, label
            assert ["nginx", "-s", "reload"] not in rec.calls, label

    def test_directory_at_target_reports_failed_instead_of_traceback(self, tmp_path, monkeypatch):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        (conf_d / "chest.conf").mkdir()  # a directory where the conf should be
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)  # must not raise
        assert result.status == bootstrap.FAILED
        assert "cannot read/write" in result.detail
        assert str(conf_d / "chest.conf") in result.detail
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_fifo_at_target_is_refused_without_being_read(self, tmp_path, monkeypatch):
        """A fifo here would block read_bytes forever; the probe checks the type first."""
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        os.mkfifo(conf_d / "chest.conf")
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        previous = signal.signal(signal.SIGALRM, _raise_on_alarm)  # a hang fails THIS test, not the whole run
        signal.alarm(5)

        try:
            result = stages_more.stage_front(ctx)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

        assert result.status == bootstrap.FAILED
        assert "not a regular file" in result.detail
        assert stat.S_ISFIFO(os.stat(conf_d / "chest.conf").st_mode)  # untouched
        assert ["nginx", "-s", "reload"] not in rec.calls

    @pytest.mark.parametrize("state", ["absent", "identical"])
    def test_reload_failure_surfaces_as_failed(self, tmp_path, monkeypatch, state):
        if state == "identical":
            self._conf_d(tmp_path, monkeypatch, _render(_profile(tmp_path)))
        else:
            (tmp_path / "conf.d").mkdir()
            monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")

        rec = _nginx_failing_recorder()
        ctx, _ = self._front_ctx(tmp_path, monkeypatch, rec)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.FAILED
        assert "reload failed" in result.detail
        # A conf that WAS written before the reload failed must be reported as changed.
        assert result.changed == (state == "absent")

    def test_dry_run_predicts_the_refusal(self, tmp_path, monkeypatch):
        self._conf_d(tmp_path, monkeypatch, _render(_profile(tmp_path)) + b"\n")
        ctx, rec = self._dry(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.FAILED
        assert not result.changed  # a plan changes nothing, whatever it predicts
        assert "dry-run:" in result.detail
        assert "would refuse" in " ".join(ctx.actions)
        assert rec.calls == []  # dry-run executed nothing

    def test_dry_run_predicts_the_other_refusals_with_their_real_reason(self, tmp_path, monkeypatch):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        (conf_d / "chest.conf").mkdir()
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._dry(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.FAILED  # directory at path
        assert not result.changed
        assert "cannot read/write" in result.detail  # …and that is the reason it gives, not "differs"
        (conf_d / "chest.conf").rmdir()
        os.symlink(tmp_path / "elsewhere" / "victim.conf", conf_d / "chest.conf")
        ctx, rec = self._dry(tmp_path, monkeypatch)
        assert stages_more.stage_front(ctx).status == bootstrap.FAILED  # dangling symlink
        assert not (tmp_path / "elsewhere").exists()
        assert rec.calls == []

    def test_dry_run_on_identical_conf_plans_a_reload(self, tmp_path, monkeypatch):
        self._conf_d(tmp_path, monkeypatch, _render(_profile(tmp_path)))
        ctx, rec = self._dry(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.OK
        assert not result.changed
        assert "would reload" in " ".join(ctx.actions)
        assert rec.calls == []

    def test_dry_run_with_no_conf_still_plans_the_write(self, tmp_path, monkeypatch):
        (tmp_path / "conf.d").mkdir()
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")
        ctx, rec = self._dry(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.OK
        assert not result.changed
        assert any("would write" in a for a in ctx.actions)
        assert rec.calls == []

    def test_dry_run_and_real_run_agree_on_every_verdict(self, tmp_path, monkeypatch):
        """The parity the probe exists for: for each starting state, the plan's
        status equals the real run's status."""

        def seed(state):
            conf_d = tmp_path / "conf.d"

            if conf_d.is_symlink() or conf_d.is_file():
                conf_d.unlink()  # the conf.d-is-file seed leaves a regular file here
            elif conf_d.is_dir():
                for stale in conf_d.rglob("*"):
                    if not stale.is_symlink():  # chmod follows links, and a dangling one would raise here
                        os.chmod(stale, 0o755)  # undo any previous 0o000 seed before removing it

                os.chmod(conf_d, 0o755)
                shutil.rmtree(conf_d)

            conf_d.mkdir()
            target = conf_d / "chest.conf"
            monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)  # default; a branch below may point it elsewhere

            if state == "identical":
                target.write_bytes(_render(_profile(tmp_path)))
            elif state == "differing":
                target.write_bytes(_hand_managed(_profile(tmp_path)))
            elif state == "directory":
                target.mkdir()
            elif state == "dangling":
                os.symlink(tmp_path / "elsewhere" / "victim.conf", target)
            elif state == "conf.d-is-file":
                conf_d.rmdir()
                conf_d.write_text("not a directory")
            elif state == "unsearchable":
                os.chmod(conf_d, 0o000)  # a plan that says "would write" here is a lie: the real run cannot even look
            elif state == "conf.d-dangling":
                conf_d.rmdir()
                os.symlink(tmp_path / "elsewhere" / "conf.d", conf_d)  # Path.exists() follows this and says "absent"
            elif state == "ancestor-is-file":
                shutil.rmtree(conf_d)
                conf_d.write_text("not a directory")  # conf.d would have to be created UNDER a regular file
            elif state == "ancestor-dangling":
                shutil.rmtree(conf_d)
                os.symlink(tmp_path / "elsewhere" / "conf.d", conf_d)  # same shape one level up: lstat(parent) sees ENOENT through it
                monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d / "conf.d")
            elif state == "unreadable":
                target.write_bytes(_render(_profile(tmp_path)))
                os.chmod(target, 0o000)  # identical bytes, unreadable: the reason must be "permission", not "differs"

            return target

        states = ["identical", "differing", "directory", "dangling", "conf.d-is-file", "conf.d-dangling", "ancestor-is-file", "ancestor-dangling"]

        if os.geteuid() != 0:
            states += ["unsearchable", "unreadable"]  # root reads straight through 0o000, so those verdicts would genuinely differ

        try:
            for state in states:
                seed(state)
                dry, _ = self._dry(tmp_path, monkeypatch)
                planned = stages_more.stage_front(dry)
                seed(state)
                real, _ = self._front_ctx(tmp_path, monkeypatch)
                actual = stages_more.stage_front(real)
                assert planned.status == actual.status, state

                if state in ("unsearchable", "unreadable"):
                    # the reason is the filesystem's, not a guess about the content
                    assert "Permission denied" in planned.detail, state
                    assert "refusing to overwrite" not in planned.detail, state
        finally:
            for path in (tmp_path / "conf.d" / "chest.conf", tmp_path / "conf.d" / "conf.d" / "chest.conf"):
                if path.is_file():  # follows links: a dangling one is False and gets unlinked with its dir below
                    os.chmod(path, 0o644)

            for d in (tmp_path / "conf.d" / "conf.d", tmp_path / "conf.d"):
                if d.is_symlink():
                    d.unlink()
                elif d.is_dir():
                    os.chmod(d, 0o755)  # let pytest's tmp cleanup into the last-seeded directory

    def _lie_once(self, monkeypatch, lies = 1):
        """The TOCTOU window: the FIRST probe says "write"; every later probe
        (the re-probe inside `except FileExistsError`) is the real one."""
        real = stages_more._front_probe
        calls = []

        def lying_once(path, conf_bytes):
            calls.append(1)
            return ("write", "") if len(calls) <= lies else real(path, conf_bytes)

        monkeypatch.setattr(stages_more, "_front_probe", lying_once)
        return calls

    def test_race_file_appearing_between_probe_and_open_is_not_clobbered(self, tmp_path, monkeypatch):
        """O_EXCL is the enforcement point: the probe said absent, a DIFFERING
        file is there anyway — the re-probe must refuse, never overwrite."""
        hand = _hand_managed(_profile(tmp_path))
        target = self._conf_d(tmp_path, monkeypatch, hand)
        calls = self._lie_once(monkeypatch)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert len(calls) == 2  # the lost race WAS re-probed
        assert result.status == bootstrap.FAILED
        assert "refusing to overwrite" in result.detail
        assert not result.changed
        assert target.read_bytes() == hand
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_race_where_the_file_vanishes_again_is_named_for_what_happened(self, tmp_path, monkeypatch):
        """Both probes say "write" yet O_EXCL refused: the path changed under us.
        The message must say THAT, not pretend a comparison took place."""
        hand = _hand_managed(_profile(tmp_path))
        target = self._conf_d(tmp_path, monkeypatch, hand)
        self._lie_once(monkeypatch, lies = 2)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.FAILED
        assert "changed under us" in result.detail
        assert "refusing to overwrite" not in result.detail
        assert target.read_bytes() == hand
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_race_with_a_byte_identical_twin_keeps_it_and_reloads(self, tmp_path, monkeypatch):
        """The other half of the lost race: the file that appeared IS ours —
        keep it, do not claim a write, still reload."""
        twin = _render(_profile(tmp_path))
        target = self._conf_d(tmp_path, monkeypatch, twin)
        os.utime(target, (0, 0))
        calls = self._lie_once(monkeypatch)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert len(calls) == 2
        assert result.status == bootstrap.OK
        assert not result.changed
        assert target.stat().st_mtime == 0  # untouched
        assert ["nginx", "-s", "reload"] in rec.calls

    def test_mkdir_refusal_is_reported_not_raised(self, tmp_path, monkeypatch):
        """EROFS / EACCES on the create: a stage reports, it does not traceback."""
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")  # absent → the probe says "write"

        def refusing_mkdir(self, *args, **kwargs):
            raise OSError(30, "Read-only file system")

        monkeypatch.setattr(Path, "mkdir", refusing_mkdir)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)  # must not raise
        assert result.status == bootstrap.FAILED
        assert "cannot create" in result.detail
        assert "Read-only file system" in result.detail
        assert not result.changed
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_open_refusal_is_reported_not_raised(self, tmp_path, monkeypatch):
        (tmp_path / "conf.d").mkdir()
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")  # conf absent in a real dir → "write"
        real_open = builtins.open

        def refusing_open(path, *args, **kwargs):
            if str(path).endswith("chest.conf"):
                raise PermissionError(13, "Permission denied")

            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", refusing_open)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)  # must not raise
        assert result.status == bootstrap.FAILED
        assert "cannot read/write" in result.detail
        assert "Permission denied" in result.detail
        assert not result.changed
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_absent_probe_reports_an_uninspectable_ancestor(self, tmp_path, monkeypatch):
        """Only reachable through a race, so pinned directly: the arm must
        report, not fall through to "write"."""
        real_lstat = os.lstat

        def refusing_lstat(path, *args, **kwargs):
            if str(path).endswith("conf.d"):
                raise PermissionError(13, "Permission denied")

            return real_lstat(path, *args, **kwargs)

        monkeypatch.setattr(stages_more.os, "lstat", refusing_lstat)
        verdict, detail = stages_more._front_probe_absent(Path(tmp_path / "conf.d" / "chest.conf"))
        assert verdict == "error"
        assert "cannot inspect" in detail
        assert "Permission denied" in detail

    def test_dangling_symlink_is_refused_and_not_followed(self, tmp_path, monkeypatch):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        elsewhere = tmp_path / "elsewhere" / "victim.conf"
        os.symlink(elsewhere, conf_d / "chest.conf")
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.FAILED
        assert "dangling symlink" in result.detail  # nothing was compared; "differs from the rendered block" would be a guess
        assert "refusing to overwrite" not in result.detail
        assert (conf_d / "chest.conf").is_symlink()
        assert not elsewhere.exists()
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_conf_d_present_as_a_file_is_reported_honestly(self, tmp_path, monkeypatch):
        (tmp_path / "conf.d").write_text("not a directory")  # the parent itself is a regular file
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")
        ctx, rec = self._front_ctx(tmp_path, monkeypatch)
        result = stages_more.stage_front(ctx)
        assert result.status == bootstrap.FAILED
        assert "not a directory" in result.detail
        assert "refusing to overwrite" not in result.detail  # the conf does not exist; that would be a lie
        assert (tmp_path / "conf.d").read_text() == "not a directory"
        assert ["nginx", "-s", "reload"] not in rec.calls
