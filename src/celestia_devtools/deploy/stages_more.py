#!/usr/bin/env python3
"""The remaining bootstrap stages (wiring slice): database, artifact fetch,
install, migrate, first-admin, front — plus verify/status/uninstall.

Every privileged command goes through the injectable executor; every HTTP
call goes through an injectable fetcher; filesystem effects land under the
profile's configurable bases. That is what makes the whole surface testable
without root, systemd, PG, or a live chest — and it is the same discipline
the landed stages already follow.

first-admin (plan §1.8): POST /api/auth/nonce then /api/auth/register — the
first registered user is auto-promoted and captcha-exempt (chest
auth/mod.rs register path); the generated password is printed exactly once
on stdout and never written anywhere else unless --password-to-file (0600).
"""

from __future__ import annotations
import json
import os
import secrets as pysecrets
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from celestia_devtools.deploy import bootstrap
from celestia_devtools.deploy.artifact import fetch as artifact_fetch
from celestia_devtools.deploy.artifact import read_index, resolve
from celestia_devtools.deploy.profile import deploy_profile
import urllib.parse
import platform
from celestia_devtools.deploy.lifecycle import _install
import urllib.request
import shutil
import stat
from celestia_devtools.deploy import ops

OK, SKIPPED, PENDING, FAILED = (bootstrap.OK, bootstrap.SKIPPED, bootstrap.PENDING, bootstrap.FAILED)
stage_result = bootstrap.stage_result
executor = Callable[..., subprocess.CompletedProcess]

def _ok(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 0, "", "")

# ── stage: database (D3) ───────────────────────────────────────────────

def stage_database(ctx: "bootstrap.stage_context") -> stage_result:
    """External mode only for the wiring slice: create the DB when the URL
    names a local file-backed admin connection is out of scope; we verify
    reachability via pg_isready and record the URL file the other stages
    read. Local-mode provisioning lands with the H→C cutover."""
    prof = ctx.profile
    url = os.environ.get("CHEST_DATABASE_URL", "")
    url_file = Path(prof.database.url_file)if prof.database.url_file else prof.host.etc_env().with_name(prof.host.face + "-db.url")

    if prof.database.mode != "external":
        return stage_result("database", FAILED, "database.mode=local lands with the C cutover; " "use external for now")

    if not url:
        if url_file.exists():
            return stage_result("database", SKIPPED, "{} already set".format(url_file))

        return stage_result("database", FAILED, "no database URL: set CHEST_DATABASE_URL or " "pre-create {}".format(url_file))

    if ctx.dry_run:
        ctx.actions.append("would write {}".format(url_file))
        return stage_result("database", OK, "dry-run: url file planned")

    url_file.parent.mkdir(parents = True, exist_ok = True)
    url_file.write_text(url + "\n", encoding = "utf-8")
    os.chmod(url_file, 0o600)
    parsed = urllib.parse.urlparse(url)
    pg_env = dict(os.environ)

    if parsed.password:
        pg_env["PGPASSWORD"] = parsed.password

    # argv must not carry credentials (R2 P2: /proc is world-readable;
    # same fix pattern as deps._pip_argv)
    proc = ctx.run(["pg_isready", "-h", parsed.hostname or "127.0.0.1", "-p", str(parsed.port or 5432), "-U", parsed.username or "postgres", "-d", parsed.path.lstrip("/") or "postgres"], timeout = 30, env = pg_env)

    if getattr(proc, "returncode", 0) != 0:
        return stage_result("database", FAILED, "pg_isready failed for the provided URL " "(continuable if the DB comes up later)")

    return stage_result("database", OK, "url file at {} (0600)".format(url_file))

# ── stages: artifact + install + migrate (D3) ──────────────────────────

def stage_artifact(ctx: "bootstrap.stage_context") -> stage_result:
    prof = ctx.profile
    src = prof.artifact.source.rstrip("/")

    try:
        index = read_index(src if src.endswith("index.toml")else src + "/index.toml")
        entry = resolve(index, prof.artifact.channel, _target())
    except Exception as exc:  # noqa: BLE001 - stage boundary
        return stage_result("artifact", FAILED, "resolve failed: {}".format(exc))

    incoming = prof.host.deploy_root() / "incoming"

    if ctx.dry_run:
        ctx.actions.append("would fetch {} -> {}".format(entry.file, incoming))
        return stage_result("artifact", OK, "dry-run: {} @ {}".format(entry.version, entry.file))

    try:
        bin_path = artifact_fetch(entry, src, incoming)
    except Exception as exc:  # noqa: BLE001
        return stage_result("artifact", FAILED, "fetch failed: {}".format(exc))

    ctx.state = getattr(ctx, "state", {})
    ctx.state["incoming_bin"] = str(bin_path)
    ctx.state["artifact_entry"] = entry
    return stage_result("artifact", OK, "{} @ {}".format(entry.version, entry.file), changed = True)

def _target() -> str:
    machine = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine(), platform.machine())
    return "{}-unknown-linux-gnu".format(machine)

def stage_install(ctx: "bootstrap.stage_context") -> stage_result:
    prof = ctx.profile
    state = getattr(ctx, "state", {})
    incoming = state.get("incoming_bin")

    if not incoming:
        return stage_result("install", FAILED, "artifact stage did not run")

    dest = prof.host.deploy_root() / "bin" / prof.host.face

    if ctx.dry_run:
        ctx.actions.append("would install {} -> {}".format(incoming, dest))
        return stage_result("install", OK, "dry-run: install planned")

    _install(Path(incoming), dest)
    return stage_result("install", OK, "binary at {}".format(dest), changed = True)

# ── stage: migrate (D3) ────────────────────────────────────────────────

def stage_migrate(ctx: "bootstrap.stage_context") -> stage_result:
    prof = ctx.profile
    binary = prof.host.deploy_root() / "bin" / prof.host.face

    if not binary.exists() and not ctx.dry_run:
        return stage_result("migrate", FAILED, "binary missing: {}".format(binary))

    if ctx.dry_run:
        ctx.actions.append("{} db-migrate".format(binary))
        return stage_result("migrate", OK, "dry-run: migrate planned")

    env = dict(os.environ)
    env_file = prof.host.etc_env()

    if env_file.exists():
        for line in env_file.read_text(encoding = "utf-8").splitlines():
            if ("=" in line) and not line.strip().startswith("#"):
                key, _, value = line.partition("=")
                env[key.strip()] = value.strip()

    proc = ctx.run([str(binary), "db-migrate"], timeout = 600, env = env)

    if getattr(proc, "returncode", 0) != 0:
        return stage_result("migrate", FAILED, "db-migrate rc={}: {}".format(proc.returncode, (getattr(proc, "stderr", "") or "")[: 120]))

    return stage_result("migrate", OK, "schema current (idempotent)")

# ── stage: first-admin (D3) ────────────────────────────────────────────

@dataclass
class http_result:
    status: int
    body: str

def _http_post(url: str, payload: dict, headers: dict | None = None, timeout: int = 30) -> http_result:
    # loopback calls: env proxies must not intercept (R2 P3-3)
    _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data = data, method = "POST")
    req.add_header("Content-Type", "application/json")

    for key, value in (headers or {}).items():
        req.add_header(key, value)

    try:
        with urllib.request.urlopen(req, timeout = timeout) as resp:
            return http_result(resp.status, resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:  # 4xx/5xx still carry a body
        return http_result(exc.code, exc.read().decode("utf-8", "replace"))

def stage_first_admin(ctx: "bootstrap.stage_context", http = None, password_gen = pysecrets.token_urlsafe) -> stage_result:
    """http defaults to the module binding (not a def-time capture) so
    tests can monkeypatch stages_more._http_post and the stage sees it."""

    if http is None:
        http = _http_post

    prof = ctx.profile

    if not prof.admin.email:
        return stage_result("first-admin", SKIPPED, "admin.email empty — first-admin is manual")

    base = "http://127.0.0.1:{}".format(prof.host.listen)
    password = password_gen(18)

    if ctx.dry_run:
        ctx.actions.append("would POST /api/auth/nonce + /api/auth/register " "for {}".format(prof.admin.email))
        return stage_result("first-admin", OK, "dry-run: registration planned")

    # the service must be up; the wiring keeps the naive order (install ->
    # migrate -> first-admin) and relies on `chest serve` booting fast
    nonce = http(base + "/api/auth/nonce", {})

    if nonce.status != 200:
        return stage_result("first-admin", FAILED, "nonce endpoint {} — is the unit running?".format(nonce.status))

    reg = http(base + "/api/auth/register", {"username": prof.admin.email, "password": password, "email": prof.admin.email}, headers = {"x-nonce": _nonce_from(nonce.body)})

    if reg.status not in (200, 201):
        return stage_result("first-admin", FAILED, "register returned {}: {}".format(reg.status, reg.body[: 120]))

    # print-once contract: stdout only; --password-to-file writes 0600
    if prof.admin.password_to_file:
        cred = Path("/root") / "{}-initial-credential".format(prof.host.face)
        cred.write_text("{}\n".format(password), encoding = "utf-8")
        os.chmod(cred, 0o600)
        print("初始口令已写入 {}（0600）".format(cred))
    else:
        print("初始管理员 {} 的口令（仅此一次显示）：{}".format(prof.admin.email, password))

    return stage_result("first-admin", OK, "registered {}".format(prof.admin.email), changed = True)

def _nonce_from(body: str) -> str:
    try:
        return json.loads(body).get("nonce", "")
    except json.JSONDecodeError:
        return ""

# ── stage: front (D4) ──────────────────────────────────────────────────

# nginx's conf.d is system-wide (not under the profile's etc_base), so it lives
# here as a module constant: production uses the real path, tests monkeypatch it.
NGINX_CONF_D = Path("/etc/nginx/conf.d")

# The refusal names both ways a conf can differ from the render, and the way out
# of the exit-1 treadmill (a hand-managed front must be able to leave this
# stage's management). `front.enabled = false` AND clearing `front.domain`:
# either alone is rejected by the profile validator / re-derived by the wizard.
_FRONT_REFUSE = "refusing to overwrite {path}: it exists and differs from the rendered block. If it came from an earlier deploy with no hand edits, move it aside and re-run. Otherwise this front is hand-managed: reconcile by hand, or stop managing it by setting `front.enabled = false` and clearing `front.domain` in the profile (this stage keeps refusing while the file differs). Overwriting would drop hand-managed locations without a word"
_FRONT_NOT_REGULAR = "refusing to touch {path}: not a regular file (fifo/device/socket) — reading it could block; reconcile by hand"
_FRONT_DANGLING = "refusing to touch {path}: it is a dangling symlink (its target is missing) — nothing was compared; reconcile by hand or remove the link"
_FRONT_VANISHED = "refusing to write {path}: it changed under us during the run (appeared, then was not byte-identical or vanished) — re-run after inspecting it"

def _front_probe_absent(conf_path: Path) -> tuple[str, str]:
    """The path is absent (lstat raised FileNotFoundError): can we create it?

    Walk up to the NEAREST EXISTING ancestor and judge THAT with ``os.stat``
    (follows links). ``os.lstat(parent)`` alone sees ENOENT through a dangling
    ancestor and would promise a write the real run's ``mkdir(parents=True)``
    cannot perform; and pathlib's exists() FOLLOWS a dangling ``conf.d`` link
    (and swallows PermissionError on 3.12+, raises on 3.11) — ``os`` calls
    behave the same on every floor and never follow by accident.
    """
    ancestor = conf_path.parent

    while True:
        try:
            os.lstat(ancestor)
            break  # this one exists; everything below it is what mkdir(parents=True) would create
        except FileNotFoundError:
            if ancestor == ancestor.parent:
                return ("write", "")  # walked to / without finding anything: nothing to be blocked by

            ancestor = ancestor.parent
        except OSError as exc:
            return ("error", "cannot inspect {}: {}".format(ancestor, exc))

    try:
        st = os.stat(ancestor)  # follows the link: a dangling ancestor raises here
    except FileNotFoundError:
        return ("error", "{} is a dangling symlink".format(ancestor))

    if not stat.S_ISDIR(st.st_mode):
        return ("error", "{} is not a directory".format(ancestor))

    return ("write", "")

def _front_probe(conf_path: Path, conf_bytes: bytes) -> tuple[str, str]:
    """Decide what the front stage would do with `conf_path`, without doing it.

    Returns ``("write" | "reload" | "refuse" | "error", detail)``. One decision
    function serves both the dry-run and the real run, so the plan and the act
    share one verdict for every state that can be inspected WITHOUT writing.
    What a dry-run cannot know — a write the filesystem will refuse (a read-only
    conf.d under an unprivileged plan, EROFS) — is reported by the real run as
    "cannot read/write"; and the TOCTOU window is closed by the real run's
    O_EXCL. ``os.lstat`` is used on purpose: ``os.path.lexists`` swallows every
    error (an unsearchable parent reads as "absent"), while ``Path.exists``
    FOLLOWS links and changed its error behaviour across Python versions
    (raises on 3.11, swallows on 3.12+) — ``os`` calls are the same everywhere,
    and a plan that says "would write" where the real run cannot even look is a lie.
    Non-regular files are refused WITHOUT being read: a fifo here would block
    the stage forever.
    """

    try:
        os.lstat(conf_path)
    except (FileNotFoundError, NotADirectoryError):
        # absent, or conf.d is a regular file so nothing can live under it
        return _front_probe_absent(conf_path)
    except OSError as exc:
        return ("error", "cannot read/write {}: {}".format(conf_path, exc))

    try:
        st = os.stat(conf_path)
    except FileNotFoundError:
        return ("refuse", _FRONT_DANGLING.format(path = conf_path))  # the link exists, its target does not: nothing was compared
    except OSError as exc:
        return ("error", "cannot read/write {}: {}".format(conf_path, exc))

    if stat.S_ISDIR(st.st_mode):
        return ("error", "cannot read/write {}: is a directory".format(conf_path))

    if not stat.S_ISREG(st.st_mode):
        return ("refuse", _FRONT_NOT_REGULAR.format(path = conf_path))

    if st.st_size != len(conf_bytes):
        return ("refuse", _FRONT_REFUSE.format(path = conf_path))  # O(1): never read a 4 GiB file to learn it differs

    try:
        same = conf_path.read_bytes() == conf_bytes  # same length is NOT same bytes: the port bump 3000→3001 is equal-length
    except OSError as exc:
        return ("error", "cannot read/write {}: {}".format(conf_path, exc))

    if same:
        return ("reload", "")

    return ("refuse", _FRONT_REFUSE.format(path = conf_path))

def stage_front(ctx: "bootstrap.stage_context") -> stage_result:
    prof = ctx.profile

    if not prof.front.enabled or not prof.front.domain:
        return stage_result("front", SKIPPED, "front disabled")

    if not ctx.dry_run and not os.path.exists(os.path.expanduser("~/.acme.sh/acme.sh")) and not _which("acme.sh", ctx):
        return stage_result("front", SKIPPED, "acme.sh missing — front stage skips (documented); " "run doctor for the hint")

    conf = _render_nginx(prof)
    conf_path = NGINX_CONF_D / "{}.conf".format(prof.host.face)
    conf_bytes = conf.encode("utf-8")

    if ctx.dry_run:
        # The plan is the probe's verdict, not a wish. (Scope note: via the CLI a
        # dry-run currently stops earlier, at `install`, because `stage_artifact`
        # records nothing in dry-run — a pre-existing gap, filed as known-live-issues L14378.)
        action, detail = _front_probe(conf_path, conf_bytes)

        if action == "write":
            ctx.actions.append("would write nginx conf")
            return stage_result("front", OK, "dry-run: front planned")

        if action == "reload":
            ctx.actions.append("would reload nginx (conf unchanged)")
            return stage_result("front", OK, "dry-run: conf already in place")

        ctx.actions.append("would refuse: " + detail)
        return stage_result("front", FAILED, "dry-run: " + detail)

    action, detail = _front_probe(conf_path, conf_bytes)

    if action in ("refuse", "error"):
        return stage_result("front", FAILED, detail)

    wrote = False

    if action == "write":
        # mkdir gets its own handler so its failures are named for what they are
        # (conf.d present as a file or a dangling symlink → EEXIST here), not
        # misreported by the open() try below as a conf that "exists".
        try:
            conf_path.parent.mkdir(parents = True, exist_ok = True)
        except OSError as exc:
            return stage_result("front", FAILED, "cannot create {}: {}".format(conf_path.parent, exc))

        try:
            # Create-only, binary: O_EXCL makes a file that appeared between the
            # probe and open() fail instead of being written through; "xb" keeps
            # write and compare one object (no newline translation, no codec).
            with open(conf_path, "xb") as fh:
                fh.write(conf_bytes)

            wrote = True
        except FileExistsError:
            # Lost the race: a byte-identical twin is fine to keep and reload.
            action, detail = _front_probe(conf_path, conf_bytes)

            if action != "reload":
                return stage_result("front", FAILED, detail or _FRONT_VANISHED.format(path = conf_path))
        except OSError as exc:
            # A directory at the path, an unreadable file, an unsearchable parent:
            # a stage reports, it does not traceback (str(exc) carries no content).
            return stage_result("front", FAILED, "cannot read/write {}: {}".format(conf_path, exc))

    # Reload runs even on an identical conf so out-of-band changes (a renewed
    # certificate, an edited include) are picked up — the pre-change behavior.
    reload = ctx.run(["nginx", "-s", "reload"], timeout = 60)

    if getattr(reload, "returncode", 0) != 0:
        return stage_result("front", FAILED, "nginx reload failed", changed = wrote)

    return stage_result("front", OK, "nginx conf at {}".format(conf_path), changed = wrote)

def _which(name: str, ctx) -> bool:
    return shutil.which(name) is not None

def _render_nginx(prof: deploy_profile) -> str:
    server_block = "server {\n"
    server_block += "  listen 443 ssl;\n"
    server_block += "  server_name " + prof.front.domain + ";\n"
    server_block += "  location / {\n"
    server_block += "    proxy_pass http://127.0.0.1:" + str(prof.host.listen) + ";\n"
    server_block += "    proxy_set_header Host $host;\n"
    server_block += "    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
    server_block += "  }\n"
    server_block += "}\n"
    return server_block

def stage_verify(ctx: "bootstrap.stage_context") -> stage_result:
    """The final gate: health + epoch + ledger via ops.verify."""

    if ctx.dry_run:
        ctx.actions.append("would verify health/epoch/ledger")
        return stage_result("verify", OK, "dry-run: verification planned")

    checks = ops.verify(ctx.profile, allow_degraded = ctx.allow_degraded)
    failures = [c for c in checks if not c.ok]

    if failures:
        return stage_result("verify", FAILED, "; ".join("{}: {}".format(c.name, c.detail)for c in failures))

    # A pass that needed the operator's override must stay on the record ON
    # THE SUCCESS PATH too: this branch is what the console and --json print,
    # and an override you only see when it fails is not a record at all.
    overrides = ["{}: {}".format(c.name, c.detail)for c in checks if c.overridden]
    detail = "; ".join("{} ok".format(c.name)for c in checks)

    if overrides:
        detail += " | allowed by --allow-degraded: " + "; ".join(overrides)

    return stage_result("verify", OK, detail)

# ── registration: the stage machine becomes complete ───────────────────

def register_stages() -> None:
    """Complete the stage machine. Called explicitly by wiring tests and
    the future CLI wiring — NOT at import time, so that non-wiring tests
    (and any import of this module for its helpers) still see the honest
    pending-slice contract."""
    bootstrap.STAGES.update({"database": stage_database, "artifact": stage_artifact, "install": stage_install, "migrate": stage_migrate, "first-admin": stage_first_admin, "front": stage_front, "verify": stage_verify})
