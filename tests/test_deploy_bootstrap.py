"""Tests for the bootstrap stage machine: order, idempotency, loud pending."""

from __future__ import annotations
import os
import shutil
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

class test_stage_front_guard:
    """The front stage renders a bare `location /` block. A conf that already
    exists and differs from it may be hand-managed (payment routes,
    auth_request, extra locations) and must survive a re-run untouched — the
    2026-12-01 lesson, where a deploy helper rewrote a vhost it did not own.

    Comparison is byte-exact on purpose: read_text would normalise CRLF and
    raise on a non-UTF-8 comment. "Close enough" is how a clobber starts.
    """

    def _ctx(self, tmp_path, monkeypatch, rec = None):
        prof = _profile(tmp_path)  # front enabled, domain acme.example
        rec = rec or _recorder()
        monkeypatch.setattr(stages_more, "_which", lambda name, ctx: True)  # acme.sh "present"
        return _ctx(prof, rec, assume_root = True), rec

    def _conf_d(self, tmp_path, monkeypatch, content: bytes | None = None) -> Path:
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        if content is not None:
            (conf_d / "chest.conf").write_bytes(content)
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        return conf_d / "chest.conf"

    def test_absent_conf_is_written_and_reloaded(self, tmp_path, monkeypatch):
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")  # conf.d does not exist yet
        ctx, rec = self._ctx(tmp_path, monkeypatch)

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.OK and result.changed
        assert (tmp_path / "conf.d" / "chest.conf").read_bytes() == stages_more._render_nginx(ctx.profile).encode("utf-8")
        assert ["nginx", "-s", "reload"] in rec.calls

    def test_identical_conf_is_left_alone_but_still_reloaded(self, tmp_path, monkeypatch):
        render = stages_more._render_nginx(_profile(tmp_path)).encode("utf-8")
        target = self._conf_d(tmp_path, monkeypatch, render)
        os.utime(target, (0, 0))  # a rewrite would stamp "now"
        ctx, rec = self._ctx(tmp_path, monkeypatch)

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.OK and not result.changed
        assert target.stat().st_mtime == 0  # untouched
        assert ["nginx", "-s", "reload"] in rec.calls  # out-of-band changes still load

    def test_differing_conf_is_refused_not_clobbered(self, tmp_path, monkeypatch):
        """The incident shape: a vhost with a hand-added payment location must
        come out byte-identical, nothing reloaded, and the result not claim a change."""
        hand_managed = stages_more._render_nginx(_profile(tmp_path)).replace(
            "  location / {",
            "  location /api/epay/ {\n    proxy_pass http://127.0.0.1:3011;\n  }\n\n  location / {",
        ).encode("utf-8")
        target = self._conf_d(tmp_path, monkeypatch, hand_managed)
        ctx, rec = self._ctx(tmp_path, monkeypatch)

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.FAILED and not result.changed
        assert "refusing to overwrite" in result.detail and str(target) in result.detail
        # The message must not assert the file IS hand-managed: a port-only
        # change from an earlier run reads the same, and following "move it
        # aside" on a real hand-managed vhost is the incident all over again.
        assert "if it came from an earlier deploy" in result.detail.lower()
        assert target.read_bytes() == hand_managed  # payment route intact
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_near_identical_conf_is_still_refused(self, tmp_path, monkeypatch):
        """Trailing newline, BOM, CRLF, and a non-UTF-8 comment are all 'not ours'."""
        render = stages_more._render_nginx(_profile(tmp_path)).encode("utf-8")
        variants = {
            "trailing-newline": render + b"\n",
            "bom": b"\xef\xbb\xbf" + render,
            "crlf": render.replace(b"\n", b"\r\n"),
            # a hand-edited vhost with a GBK comment: read_text would traceback here
            "gbk-comment": render.replace(b"server {", b"server { # \xd6\xa7\xb8\xb6\xc2\xb7\xd3\xc9\n"),
        }
        for label, content in variants.items():
            shutil.rmtree(tmp_path / "conf.d", ignore_errors = True)
            target = self._conf_d(tmp_path, monkeypatch, content)
            ctx, rec = self._ctx(tmp_path, monkeypatch)

            result = stages_more.stage_front(ctx)

            assert result.status == bootstrap.FAILED, label
            assert target.read_bytes() == content, label
            assert ["nginx", "-s", "reload"] not in rec.calls, label

    def test_directory_at_target_reports_failed_instead_of_traceback(self, tmp_path, monkeypatch):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        (conf_d / "chest.conf").mkdir()  # a directory where the conf should be
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._ctx(tmp_path, monkeypatch)

        result = stages_more.stage_front(ctx)  # must not raise

        assert result.status == bootstrap.FAILED
        assert "cannot read/write" in result.detail and str(conf_d / "chest.conf") in result.detail
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_reload_failure_surfaces_as_failed(self, tmp_path, monkeypatch):
        render = stages_more._render_nginx(_profile(tmp_path)).encode("utf-8")
        self._conf_d(tmp_path, monkeypatch, render)
        rec = _nginx_failing_recorder()
        ctx, _ = self._ctx(tmp_path, monkeypatch, rec)

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.FAILED and "reload failed" in result.detail

    def test_dry_run_predicts_the_refusal(self, tmp_path, monkeypatch):
        render = stages_more._render_nginx(_profile(tmp_path)).encode("utf-8") + b"\n"
        self._conf_d(tmp_path, monkeypatch, render)
        ctx, rec = self._ctx(tmp_path, monkeypatch)
        ctx.dry_run = True

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.FAILED and "dry-run:" in result.detail
        assert "would refuse" in " ".join(ctx.actions)
        assert rec.calls == []  # dry-run executed nothing

    def test_dry_run_predicts_the_other_refusals_too(self, tmp_path, monkeypatch):
        """A directory at the path and a dangling symlink both refuse in the real
        run; the plan must say so rather than promise a write."""
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        (conf_d / "chest.conf").mkdir()
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._ctx(tmp_path, monkeypatch)
        ctx.dry_run = True
        assert stages_more.stage_front(ctx).status == bootstrap.FAILED  # directory at path

        (conf_d / "chest.conf").rmdir()
        os.symlink(tmp_path / "elsewhere" / "victim.conf", conf_d / "chest.conf")
        ctx, rec = self._ctx(tmp_path, monkeypatch)
        ctx.dry_run = True
        assert stages_more.stage_front(ctx).status == bootstrap.FAILED  # dangling symlink
        assert not (tmp_path / "elsewhere").exists() and rec.calls == []

    def test_dry_run_with_no_conf_still_plans_the_write(self, tmp_path, monkeypatch):
        (tmp_path / "conf.d").mkdir()
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")
        ctx, rec = self._ctx(tmp_path, monkeypatch)
        ctx.dry_run = True

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.OK and any("would write" in a for a in ctx.actions)
        assert rec.calls == []

    def test_race_file_appearing_between_exists_and_open_is_not_clobbered(self, tmp_path, monkeypatch):
        """The create-only write is the enforcement point: exists() said no, the
        file is there anyway — O_EXCL must refuse, never overwrite."""
        hand = stages_more._render_nginx(_profile(tmp_path)).encode("utf-8") + b"\n"
        target = self._conf_d(tmp_path, monkeypatch, hand)
        real_exists = Path.exists
        monkeypatch.setattr(Path, "exists", lambda self: False if self == target else real_exists(self))  # the TOCTOU window
        ctx, rec = self._ctx(tmp_path, monkeypatch)

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.FAILED and "refusing to overwrite" in result.detail
        assert target.read_bytes() == hand and ["nginx", "-s", "reload"] not in rec.calls

    def test_dangling_symlink_is_refused_and_not_followed(self, tmp_path, monkeypatch):
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        elsewhere = tmp_path / "elsewhere" / "victim.conf"
        os.symlink(elsewhere, conf_d / "chest.conf")
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", conf_d)
        ctx, rec = self._ctx(tmp_path, monkeypatch)

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.FAILED and "refusing to overwrite" in result.detail
        assert (conf_d / "chest.conf").is_symlink() and not elsewhere.exists()
        assert ["nginx", "-s", "reload"] not in rec.calls

    def test_conf_d_present_as_a_file_reports_cannot_create(self, tmp_path, monkeypatch):
        (tmp_path / "conf.d").write_text("not a directory")  # the parent itself is a regular file
        monkeypatch.setattr(stages_more, "NGINX_CONF_D", tmp_path / "conf.d")
        ctx, rec = self._ctx(tmp_path, monkeypatch)

        result = stages_more.stage_front(ctx)

        assert result.status == bootstrap.FAILED and "cannot create" in result.detail
        assert "refusing to overwrite" not in result.detail  # the conf does not exist; that message would be a lie
        assert (tmp_path / "conf.d").read_text() == "not a directory"
        assert ["nginx", "-s", "reload"] not in rec.calls
