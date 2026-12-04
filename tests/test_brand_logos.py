"""brand-logos: sibling-first resolution, fail-closed content check, the lock.

Offline by construction: the network path is injected (`fetcher=`) and every
fixture logo is synthesized in ``tmp_path``, so no test reaches the internet and
no test depends on which sibling checkouts this machine happens to carry. Every
Git fixture builds its **own** throwaway repository (with `-b main`), so the
ignore and branch logic is exercised without inheriting this checkout's
configuration — or its shared pre-commit hook, which refuses commits in a
directory the workspace scanner cannot identify.
"""

from __future__ import annotations
import hashlib
import inspect
import json
import os
import subprocess
import sys
import time
from pathlib import Path
import pytest
from celestia_devtools.brand import logos

try:  # POSIX only: the mutex this file proves is `fcntl.flock`.
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

SLUG = "arona"
#: One concurrent writer. Each run pushes different bytes for the same slug, so
#: without the flock the last writer of the logo and the last writer of the
#: lock can come from different processes.
WORKER = """
import sys
import time
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from celestia_devtools.brand import logos

out = Path(sys.argv[1])
tag = sys.argv[2]
payload = b"RIFF" + (8).to_bytes(4, "little") + b"WEBP" + tag.encode()

# Widen the window between the logo write and the lock write, so a run without
# the mutex really does interleave (the natural window is microseconds).
real_write = logos.write_atomic

def write_both(path, data):
    real_write(path, data)
    time.sleep(1.0)

logos.write_atomic = write_both
results = logos.run_fetch(out, ["arona"], out, env = {}, refresh = True, fetcher = lambda slug: (payload, "network"))
assert all(r.ok for r in results), [r.detail for r in results]
"""

#: Runs one `brand-logos` command in a child process (the mutex test needs a
#: separate process: `flock` contends per open file description, not per thread).
CLI_CHILD = """
import sys
sys.path.insert(0, sys.argv[3])
from celestia_devtools.brand import logos
sys.exit(logos.main(sys.argv[4:]))
"""

#: MUT:s3-1-unscrubbed drops the `scrub()` call in `main()`'s `--verbose`
#: traceback branch -> the proxy userinfo in the traceback reaches stderr; the
#: pin is test_the_verbose_traceback_is_scrubbed_too red. (`_stderr` scrubs too,
#: and the same token reaches stderr through it, so a blade that only
#: unscreened `_stderr` reds that pin as well.)
#: A proxy URL with userinfo: the red line is that this token never prints.
PROXY = "http://alice:S3CRETPROXYTOKEN@10.9.9.9:3128"
IDENTITY = ("-c", "user.name=fixture", "-c", "user.email=fixture@example.com")

def fake_webp(payload: bytes = b"logo-bytes") -> bytes:
    """A minimal well-formed WebP container: RIFF header, WEBP form type."""
    return b"RIFF" + len(payload).to_bytes(4, "little") + b"WEBP" + payload

#: Every fixture git call carries `core.hooksPath=/dev/null`: this host's global
#: config points at the workspace hook tree, and that pre-commit refuses to run
#: in a directory the workspace scanner cannot identify — a fixture commit in
#: `tmp_path` would die there. The fixtures are not the workspace, so the hook
#: is an external coordinate of this host, not something this repository's code
#: decides; `test_fixture_commits_bypass_the_workspace_hook` asserts the fixture
#: really carries it.
_NO_SHARED_HOOKS = ("-c", "core.hooksPath=/dev/null")

def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *_NO_SHARED_HOOKS, *args], capture_output = True, text = True)

def make_repo(root: Path, *, branch: str = "main", gitignore: str | None = "brand/logos/\n") -> Path:
    """A throwaway git repository at `root` on `branch` (initialized fresh, with
    every git call here overriding the caller's config)."""  # comment-gate-ok: states the fixture's own construction steps (fresh init on the requested branch, config overridden per call via _NO_SHARED_HOOKS) and claims no behaviour of the command under test
    root.mkdir(parents = True, exist_ok = True)
    assert git(root, "init", "-q", "-b", branch).returncode == 0

    if gitignore is not None:
        (root / ".gitignore").write_text(gitignore, encoding = "utf-8")
        git(root, "add", ".gitignore")

    return root

def commit(repo: Path, message: str = "✨ Add a fixture file.") -> None:
    assert git(repo, "add", "-A").returncode == 0
    r = git(repo, *IDENTITY, "commit", "-q", "-m", message)
    assert r.returncode == 0, r.stderr

def test_fixture_commits_bypass_the_workspace_hook(tmp_path):
    """The fixture really carries `core.hooksPath=/dev/null` (see `_NO_SHARED_HOOKS`)."""
    repo = make_repo(tmp_path / "app")
    assert git(repo, "config", "--get", "core.hooksPath").stdout.strip() == "/dev/null"

def _sibling(root: Path, slug: str = SLUG, data: bytes | None = None) -> Path:
    """A fake celestia-island.github.io checkout beside `root`."""
    repo = root.parent / logos.LOGOS_REPO
    (repo / "res" / "logos").mkdir(parents = True)
    (repo / "res" / "logos" / f"{slug}.webp").write_bytes(fake_webp() if data is None else data)
    return repo

def _no_env(monkeypatch) -> None:
    monkeypatch.delenv(logos.LOGOS_ENV_VAR, raising = False)

def _fetch(tmp_path, slugs, monkeypatch, fetcher = None, refresh = False, repo_root = None, quiet = True, limit = logos.MAX_BYTES):
    _no_env(monkeypatch)
    root = repo_root or (tmp_path / "repo")
    root.mkdir(parents = True, exist_ok = True)
    calls = []

    def default_fetch(slug: str):
        calls.append(slug)
        return fake_webp((slug + "-payload").encode()), "network"

    injected = fetcher if fetcher is not None else default_fetch
    out = tmp_path / "out"
    results = logos.run_fetch(out, list(slugs), root, refresh = refresh, fetcher = injected, limit = limit)

    # Nothing here prints: run_fetch returns verdicts, main() reports them. A
    # test that asserts on stderr drives the CLI instead.
    if not quiet:
        logos._report(results)

    return out, results, calls, root

class test_slug_validation:
    @pytest.mark.parametrize("slug", ["a", "celestia", "arona-v2", "0.721", "a.b_c-d"])
    def test_accepts_real_slugs(self, slug):
        assert logos._validate_slugs([slug]) == [slug]

    @pytest.mark.parametrize("slug", ["", ".", "..", "../etc/passwd", "a/b", "/abs", ".hidden", "-lead", "UPPER", "a b", "arona\n", "arona\nrm"])
    def test_refuses_traversal_and_empty(self, slug, capsys):
        assert logos._validate_slugs([slug]) == []
        assert "not a valid slug" in capsys.readouterr().err

    def test_a_trailing_newline_is_not_a_slug(self):
        """`re.match` + `$` accepts a trailing newline; `fullmatch` does not.
        # MUT:s3-2-match - `SLUG_RE.fullmatch` back to `SLUG_RE.match` ->
        test_a_trailing_newline_is_not_a_slug red.
        """
        assert logos._validate_slugs(["arona\n"]) == []
        assert logos._validate_slugs(["arona"]) == ["arona"]

    def test_a_slug_with_the_extension_is_told_why(self, capsys):
        """`celestia.webp` would be fetched as `<slug>.webp.webp` and 404 opaquely."""
        assert logos._validate_slugs(["celestia.webp"]) == []
        assert "without the .webp extension" in capsys.readouterr().err

    def test_only_bad_slugs_is_a_usage_error(self, tmp_path, capsys):
        rc = logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "../evil"])
        assert rc == logos.EXIT_USAGE
        assert "not a valid slug" in capsys.readouterr().err
        assert not (tmp_path / "out").exists()

class test_sibling_first:
    def test_sibling_serves_the_logo_without_the_network(self, tmp_path, monkeypatch):
        root = tmp_path / "codespace" / "arona"
        site = _sibling(root, data = fake_webp(b"sibling"))
        _no_env(monkeypatch)

        def never(slug: str):
            raise AssertionError(f"network must not be reached for {slug}")

        out = tmp_path / "out"
        results = logos.run_fetch(out, [SLUG], root, fetcher = never)
        assert [r.ok for r in results] == [True]
        assert results[0].source == "sibling"
        assert (out / f"{SLUG}.webp").read_bytes() == (site / "res" / "logos" / f"{SLUG}.webp").read_bytes()

    def test_worktree_sibling_under_the_workspace_root_is_found(self, tmp_path, monkeypatch):
        """A `_worktree/<repo>/<slug>` tree's siblings live at the workspace root."""
        _no_env(monkeypatch)
        workspace = tmp_path / "codespace"
        root = workspace / "_worktree" / "arona" / "feat-x"
        root.mkdir(parents = True)
        site = workspace / logos.LOGOS_REPO
        (site / "res" / "logos").mkdir(parents = True)
        (site / "res" / "logos" / f"{SLUG}.webp").write_bytes(fake_webp(b"workspace"))
        resolved, origin = logos.resolve_logos_root(root)
        assert (resolved, origin) == (site.resolve(), "sibling")

    def test_sibling_without_this_slug_falls_back_to_the_network(self, tmp_path, monkeypatch):
        root = tmp_path / "repo"
        _sibling(root, slug = "celestia")  # the checkout exists, this logo does not
        out, results, calls, _ = _fetch(tmp_path, [SLUG], monkeypatch, repo_root = root)
        assert calls == [SLUG]
        assert (results[0].source == "network") and results[0].ok

    def test_no_sibling_means_network(self, tmp_path, monkeypatch):
        out, results, calls, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        assert calls == [SLUG]
        assert results[0].source == "network"

class test_env_override:
    def test_env_root_beats_the_sibling(self, tmp_path, monkeypatch):
        root = tmp_path / "repo"
        root.mkdir()
        _sibling(root, data = fake_webp(b"sibling"))
        elsewhere = tmp_path / "elsewhere" / logos.LOGOS_REPO
        (elsewhere / "res" / "logos").mkdir(parents = True)
        (elsewhere / "res" / "logos" / f"{SLUG}.webp").write_bytes(fake_webp(b"env"))
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(elsewhere))
        resolved, origin = logos.resolve_logos_root(root)
        assert (resolved, origin) == (elsewhere.resolve(), "env")
        out = tmp_path / "out"
        results = logos.run_fetch(out, [SLUG], root, fetcher = lambda slug: (_ for _ in ()).throw(AssertionError("network")))
        assert results[0].source in ("sibling", "env")
        assert (out / f"{SLUG}.webp").read_bytes() == fake_webp(b"env")

    def test_env_root_pointing_nowhere_warns_and_keeps_looking(self, tmp_path, monkeypatch, capsys):
        root = tmp_path / "repo"
        root.mkdir()
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(tmp_path / "not-a-site"))
        resolved, origin = logos.resolve_logos_root(root)
        assert (resolved, origin) == (None, "none")
        assert logos.LOGOS_ENV_VAR in capsys.readouterr().err

class test_content_check:
    def test_html_body_is_refused_and_named(self, tmp_path, monkeypatch, capsys):
        html = b"<!DOCTYPE html><html><body>404 Not Found</body></html>"
        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = lambda slug: (html, "network"), quiet = False)
        assert [r.status for r in results] == ["failed"]
        err = capsys.readouterr().err
        assert (SLUG in err) and ("network" in err) and ("RIFF" in err)
        assert not (out / f"{SLUG}.webp").exists()

    def test_404_page_exits_1(self, tmp_path, monkeypatch, capsys):
        root = tmp_path / "repo"
        root.mkdir()
        _no_env(monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (b"<html><title>404</title></html>", "network"))
        rc = logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "--repo-root", str(root), SLUG])
        assert rc == logos.EXIT_FAILED
        assert "not a RIFF container" in capsys.readouterr().err
        assert not (tmp_path / "out" / f"{SLUG}.webp").exists()

    def test_wrong_magic_number_is_refused(self, tmp_path, monkeypatch, capsys):
        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = lambda slug: (b"GIF89a-whatever", "network"), quiet = False)
        assert results[0].status == "failed"
        assert "not a RIFF container" in capsys.readouterr().err

    def test_riff_but_not_webp_is_refused(self, tmp_path, monkeypatch, capsys):
        bad = b"RIFF\x10\x00\x00\x00WAVEfmt "
        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = lambda slug: (bad, "network"), quiet = False)
        assert results[0].status == "failed"
        assert "not WebP" in capsys.readouterr().err

    def test_empty_body_is_refused(self, tmp_path, monkeypatch, capsys):
        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = lambda slug: (b"", "network"), quiet = False)
        assert results[0].status == "failed"
        assert "empty body" in capsys.readouterr().err

    def test_oversized_body_is_refused(self, tmp_path, monkeypatch, capsys):
        huge = fake_webp(b"x" * logos.MAX_BYTES)
        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = lambda slug: (huge, "network"), quiet = False)
        assert results[0].status == "failed"
        assert "exceeds" in capsys.readouterr().err

    def test_a_raising_fetcher_fails_the_slug_not_the_run(self, tmp_path, monkeypatch, capsys):
        def boom(slug: str):
            raise logos.logo_error(f"{slug} (network https://example.invalid): URLError: refused")

        out, results, _, _ = _fetch(tmp_path, [SLUG, "celestia"], monkeypatch, fetcher = boom, quiet = False)
        assert [r.status for r in results] == ["failed", "failed"]
        err = capsys.readouterr().err
        assert (SLUG in err) and ("celestia" in err)

    def test_unexpected_exception_from_the_transport_fails_closed(self, tmp_path, monkeypatch, capsys):
        def boom(slug: str):
            raise OSError("connection reset by peer")

        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = boom, quiet = False)
        assert results[0].status == "failed"
        assert "connection reset" in capsys.readouterr().err

class test_size_limit:
    def test_the_default_is_four_mebibytes(self):
        """The family's largest logo is 892,162 bytes; the old 1 MiB default left
        a 15% margin."""
        assert logos.MAX_BYTES == (4 * 1024 * 1024)

    @pytest.mark.parametrize("total, accepted", [(1023, True), (1024, True), (1025, False), (2048, False)])
    def test_the_boundary_is_inclusive_and_overridable(self, tmp_path, monkeypatch, total, accepted):
        payload = fake_webp(b"x" * (total - 12))  # RIFF(4) + size(4) + WEBP(4)
        assert len(payload) == total
        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = lambda slug: (payload, "network"), limit = 1024)
        assert results[0].ok is accepted

    def test_a_bad_cli_value_is_a_usage_error(self, tmp_path, capsys):
        assert logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "--max-bytes", "0", SLUG]) == logos.EXIT_USAGE
        assert "--max-bytes" in capsys.readouterr().err

    def test_the_cli_flag_reaches_verify_too(self, tmp_path, monkeypatch):
        """The wire is `main()`, not `run_verify`'s default: a 25-byte logo with
        `--max-bytes 20` must fail verify through the CLI."""
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        _no_env(monkeypatch)
        monkeypatch.chdir(tmp_path)
        assert len((out / f"{SLUG}.webp").read_bytes()) == 25
        assert logos.main(["verify", "--out", str(out), "--max-bytes", "20", SLUG]) == logos.EXIT_FAILED
        assert logos.main(["verify", "--out", str(out), SLUG]) == logos.EXIT_OK

class test_size_limit_fetch_path:
    def test_a_sibling_logo_larger_than_max_bytes_is_refused_by_fetch(self, tmp_path, monkeypatch):
        """`run_fetch(..., limit=)` is the wire the CLI flag uses; a sibling
        file bigger than the budget must fail the slug, not be written."""
        root = tmp_path / "repo"
        site = _sibling(root, data = fake_webp(b"x" * 200))
        _no_env(monkeypatch)
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(site))
        out = tmp_path / "out"
        results = logos.run_fetch(out, [SLUG], root, fetcher = lambda slug: (_ for _ in ()).throw(AssertionError("network")), limit = 64)
        assert [r.status for r in results] == ["failed"]
        assert "exceeds the 64-byte limit" in results[0].detail
        assert not (out / f"{SLUG}.webp").exists()

    def test_the_cli_flag_reaches_fetch_too(self, tmp_path, monkeypatch):
        # MUT:s3-fetch-limit - `main` passes MAX_BYTES instead of the flag ->
        # this test red (assert 0 == 1); the pin above stays green, because it
        # calls `run_fetch(..., limit=)` directly and never goes through `main`.
        root = tmp_path / "repo"
        site = _sibling(root, data = fake_webp(b"x" * 200))
        _no_env(monkeypatch)
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(site))
        rc = logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "--repo-root", str(root), "--max-bytes", "64", SLUG])
        assert rc == logos.EXIT_FAILED
        assert not (tmp_path / "out" / f"{SLUG}.webp").exists()

class test_network_source:
    def test_the_url_is_the_main_raw_url(self):
        """The ledger names the `main` raw URL, not the Pages host (which 404s
        every /res/logos/*.webp)."""
        assert logos.LOGOS_URL == "https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main"
        assert f"{logos.LOGOS_URL}/{logos.LOGOS_RELDIR.as_posix()}/arona.webp" == "https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/arona.webp"

    def test_fetch_logo_requests_the_raw_url(self, monkeypatch):
        seen = {}

        class _response:
            headers: dict = {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size):
                return fake_webp(b"network")

        class _opener:
            def open(self, request, timeout = None):
                seen["url"] = request.full_url
                seen["ua"] = request.get_header("User-agent")
                return _response()

        monkeypatch.setattr(logos, "proxy_opener", lambda: _opener())
        data, source = logos.fetch_logo("arona")
        assert seen["url"] == "https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/arona.webp"
        assert seen["ua"] == logos.USER_AGENT
        assert (data, source) == (fake_webp(b"network"), "network")

    def test_a_transport_error_names_slug_and_url(self, monkeypatch):
        class _opener:
            def open(self, request, timeout = None):
                raise OSError("Connection reset by peer")

        monkeypatch.setattr(logos, "proxy_opener", lambda: _opener())

        with pytest.raises(logos.logo_error) as excinfo:
            logos.fetch_logo("arona")

        assert "arona" in str(excinfo.value)
        assert "raw.githubusercontent.com" in str(excinfo.value)

    def test_an_oversized_body_reports_the_declared_length(self, monkeypatch):
        """A body past the cap must say how big it really is, not echo the cap."""

        class _response:
            headers = {"Content-Length": str(9 * 1024 * 1024)}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size):
                return b"x" * size

        class _opener:
            def open(self, request, timeout = None):
                return _response()

        monkeypatch.setattr(logos, "proxy_opener", lambda: _opener())

        with pytest.raises(logos.logo_error) as excinfo:
            logos.fetch_logo("arona", limit = 1024)

        assert f"{9 * 1024 * 1024} bytes exceeds the 1024-byte limit" in str(excinfo.value)

    def test_an_oversized_body_with_no_content_length_says_only_greater_than(self, monkeypatch):
        class _response:
            headers: dict = {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size):
                return b"x" * size

        class _opener:
            def open(self, request, timeout = None):
                return _response()

        monkeypatch.setattr(logos, "proxy_opener", lambda: _opener())

        with pytest.raises(logos.logo_error) as excinfo:
            logos.fetch_logo("arona", limit = 1024)

        assert "> 1024 bytes" in str(excinfo.value)

class test_redaction:
    TOKEN = "S3CRETPROXYTOKEN"

    def test_a_proxy_userinfo_never_reaches_stderr(self, tmp_path, monkeypatch, capsys):
        """A transport that echoes the proxy URL (what a refused tunnel does)
        must not put its userinfo on stderr — the credential red line."""
        _no_env(monkeypatch)
        monkeypatch.setenv("HTTPS_PROXY", PROXY)

        class _opener:
            def open(self, request, timeout = None):
                raise OSError(f"tunnel through {PROXY} refused")

        monkeypatch.setattr(logos, "proxy_opener", lambda: _opener())
        rc = logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "--repo-root", str(tmp_path / "root"), SLUG])
        captured = capsys.readouterr()
        assert rc == logos.EXIT_FAILED
        assert self.TOKEN not in (captured.out + captured.err)
        assert "10.9.9.9:3128" in captured.err

    def test_a_proxy_userinfo_never_reaches_stdout(self, tmp_path, monkeypatch, capsys):
        _no_env(monkeypatch)
        monkeypatch.setenv("HTTPS_PROXY", PROXY)

        class _opener:
            def open(self, request, timeout = None):
                raise OSError(f"tunnel through {PROXY} refused")

        monkeypatch.setattr(logos, "proxy_opener", lambda: _opener())
        logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "--repo-root", str(tmp_path / "root"), SLUG])
        captured = capsys.readouterr()
        assert captured.out == ""
        assert self.TOKEN not in captured.err

    def test_the_env_warning_is_redacted_too(self, tmp_path, monkeypatch, capsys):
        """A declared root whose URL carries userinfo must not echo it back."""
        _no_env(monkeypatch)
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, f"https://alice:{self.TOKEN}@10.9.9.9/not-a-site")
        resolved, origin = logos.resolve_logos_root(tmp_path / "repo")
        assert (resolved, origin) == (None, "none")
        err = capsys.readouterr().err
        assert "has no res/logos/" in err
        assert self.TOKEN not in err
        assert "alice" not in err

    def test_scrub_is_the_only_redaction_surface(self):
        """`scrub` is what the command runs; `netproxy.redact` is not called by
        it (that helper answers "what is this URL's host", which truncates)."""
        source = inspect.getsource(logos)
        assert ".redact(" not in source.replace("netproxy.redact()", "")
        assert self.TOKEN not in logos.scrub(f"see {PROXY} now")

    def test_prose_keeps_its_words_and_loses_the_credentials(self, tmp_path, monkeypatch, capsys):
        """`netproxy.redact` alone answers "what is this URL's host": on a
        sentence it would truncate the sentence and on non-URL text it passes
        through. The scrub masks in place."""
        _no_env(monkeypatch)
        sentence = f"tunnel through {PROXY} refused while fetching arona from the sibling"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (_ for _ in ()).throw(logos.logo_error(sentence)))
        assert logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "--repo-root", str(tmp_path), SLUG]) == logos.EXIT_FAILED
        err = capsys.readouterr().err
        assert self.TOKEN not in err
        assert "tunnel through" in err
        assert "refused while fetching arona from the sibling" in err

    def test_scrub_only_touches_url_shapes(self):
        assert logos.scrub("no urls here, just words") == "no urls here, just words"
        assert "***:***@" not in logos.scrub("plain 10.9.9.9:3128 host")
        assert self.TOKEN not in logos.scrub(f"x {PROXY} y")

class test_lock:
    def test_lines_are_reported_in_the_documented_shape(self, tmp_path, monkeypatch, capsys):
        payload = fake_webp(b"report-shape")
        root = tmp_path / "repo"
        root.mkdir()
        _no_env(monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (payload, "network"))
        rc = logos.main(["fetch", "--out", str(tmp_path / "out"), "--allow-tracked", "--repo-root", str(root), SLUG])
        stdout = capsys.readouterr().out.strip()
        assert rc == logos.EXIT_OK
        assert (tmp_path / "out" / f"{SLUG}.webp").read_bytes() == payload
        assert stdout == f"ok {SLUG} network {hashlib.sha256(payload).hexdigest()[:12]} {len(payload)}"

    def test_lock_records_every_field(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        document = json.loads((out / logos.LOCK_NAME).read_text(encoding = "utf-8"))
        entry = document["logos"][SLUG]
        assert set(entry) == {"file", "sha256", "bytes", "source", "fetched_at"}
        assert entry["file"] == f"{SLUG}.webp"
        assert entry["sha256"] == hashlib.sha256((out / f"{SLUG}.webp").read_bytes()).hexdigest()
        assert entry["bytes"] == len((out / f"{SLUG}.webp").read_bytes())
        assert entry["source"] == "network"
        assert entry["fetched_at"].endswith("Z")

    def test_the_guard_file_is_not_a_logo(self, tmp_path, monkeypatch):
        """The mutex file is `<out>/.brand-logos.lock`, the lock's entries are
        the slugs, and the only `*.webp` in `--out` is the logo."""
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        assert (out / logos.GUARD_NAME).is_file()
        assert sorted(p.name for p in out.glob("*.webp")) == [f"{SLUG}.webp"]
        assert set(json.loads((out / logos.LOCK_NAME).read_text(encoding = "utf-8"))["logos"]) == {SLUG}

    def test_second_fetch_is_idempotent(self, tmp_path, monkeypatch):
        out, first, calls, root = _fetch(tmp_path, [SLUG], monkeypatch)
        lock_before = (out / logos.LOCK_NAME).read_bytes()
        results = logos.run_fetch(out, [SLUG], root, fetcher = lambda slug: (fake_webp(b"different"), "network"))
        assert [r.status for r in results] == ["unchanged"]
        assert (out / logos.LOCK_NAME).read_bytes() == lock_before

    def test_drift_fails_unless_refreshed(self, tmp_path, monkeypatch, capsys):
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / f"{SLUG}.webp").write_bytes(fake_webp(b"edited-by-hand"))
        results = logos.run_fetch(out, [SLUG], root, fetcher = lambda slug: (fake_webp(b"remote"), "network"))
        assert [r.status for r in results] == ["drifted"]
        assert "--refresh" in results[0].detail
        assert (out / f"{SLUG}.webp").read_bytes() == fake_webp(b"edited-by-hand")  # untouched

    def test_drift_exits_1(self, tmp_path, monkeypatch):
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / f"{SLUG}.webp").write_bytes(fake_webp(b"edited-by-hand"))
        _no_env(monkeypatch)
        rc = logos.main(["fetch", "--out", str(out), "--allow-tracked", "--repo-root", str(root), SLUG])
        assert rc == logos.EXIT_FAILED

    def test_refresh_adopts_the_new_bytes_and_rewrites_the_lock(self, tmp_path, monkeypatch):
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / f"{SLUG}.webp").write_bytes(fake_webp(b"edited-by-hand"))
        new_bytes = fake_webp(b"from-remote")
        results = logos.run_fetch(out, [SLUG], root, refresh = True, fetcher = lambda slug: (new_bytes, "network"))
        assert [r.status for r in results] == ["ok"]
        assert (out / f"{SLUG}.webp").read_bytes() == new_bytes
        entry = json.loads((out / logos.LOCK_NAME).read_text(encoding = "utf-8"))["logos"][SLUG]
        assert entry["sha256"] == hashlib.sha256(new_bytes).hexdigest()

    def test_refresh_is_a_no_op_while_the_lock_still_matches(self, tmp_path, monkeypatch):
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        lock_before = (out / logos.LOCK_NAME).read_bytes()
        # The remote still serves the same bytes: --refresh re-reads them, finds
        # nothing new, and must not rewrite the lock.
        results = logos.run_fetch(out, [SLUG], root, refresh = True, fetcher = lambda slug: (fake_webp((slug + "-payload").encode()), "network"))
        assert [r.status for r in results] == ["unchanged"]
        assert (out / logos.LOCK_NAME).read_bytes() == lock_before

class test_lock_integrity:
    def test_an_unreadable_lock_is_a_hard_failure(self, tmp_path, monkeypatch, capsys):
        """Degrading a broken lock to "no lock" would silently disarm drift."""
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / logos.LOCK_NAME).write_text("{not json", encoding = "utf-8")
        rc = logos.main(["verify", "--out", str(out), "--repo-root", str(root), SLUG])
        assert rc == logos.EXIT_FAILED
        assert "unreadable lock" in capsys.readouterr().err

    def test_an_unknown_schema_is_refused(self, tmp_path, monkeypatch, capsys):
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        document = json.loads((out / logos.LOCK_NAME).read_text(encoding = "utf-8"))
        document["schema"] = logos.LOCK_SCHEMA + 99
        (out / logos.LOCK_NAME).write_text(json.dumps(document), encoding = "utf-8")

        with pytest.raises(logos.logo_error) as excinfo:
            logos.run_fetch(out, [SLUG], root)

        assert "schema" in str(excinfo.value)
        assert logos.main(["verify", "--out", str(out), "--repo-root", str(root), SLUG]) == logos.EXIT_FAILED
        assert "schema" in capsys.readouterr().err

    def test_a_lock_without_a_logos_table_is_refused(self, tmp_path, monkeypatch, capsys):
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / logos.LOCK_NAME).write_text(json.dumps({"schema": logos.LOCK_SCHEMA}), encoding = "utf-8")
        assert logos.main(["verify", "--out", str(out), "--repo-root", str(root), SLUG]) == logos.EXIT_FAILED
        assert "no logos table" in capsys.readouterr().err

    def test_a_lock_that_is_not_an_object_is_refused(self, tmp_path, monkeypatch, capsys):
        out, _, _, root = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / logos.LOCK_NAME).write_text("[]", encoding = "utf-8")
        assert logos.main(["verify", "--out", str(out), "--repo-root", str(root), SLUG]) == logos.EXIT_FAILED
        assert "not an object" in capsys.readouterr().err

class test_verify:
    def test_verify_passes_offline_and_never_networks(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda *a, **k: (_ for _ in ()).throw(AssertionError("verify must not fetch")))
        results = logos.run_verify(out, [SLUG])
        assert [r.status for r in results] == ["ok"]

    def test_verify_reports_a_missing_file(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / f"{SLUG}.webp").unlink()
        results = logos.run_verify(out, [SLUG])
        assert results[0].status == "missing"
        assert "brand-logos fetch" in results[0].detail

    def test_verify_on_a_directory_that_does_not_exist(self, tmp_path):
        results = logos.run_verify(tmp_path / "nope", [SLUG])
        assert [r.status for r in results] == ["missing"]
        assert not (tmp_path / "nope").exists()

    def test_verify_reports_drift(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / f"{SLUG}.webp").write_bytes(fake_webp(b"tampered"))
        assert [r.status for r in logos.run_verify(out, [SLUG])] == ["drifted"]

    def test_verify_refuses_a_non_webp_file(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / f"{SLUG}.webp").write_bytes(b"<html>nope</html>")
        assert [r.status for r in logos.run_verify(out, [SLUG])] == ["invalid"]

    def test_unlocked_file_needs_the_explicit_flag(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        (out / logos.LOCK_NAME).unlink()
        assert [r.status for r in logos.run_verify(out, [SLUG])] == ["missing"]
        assert [r.status for r in logos.run_verify(out, [SLUG], allow_unlocked = True)] == ["ok"]

    def test_verify_exit_code(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        _no_env(monkeypatch)
        assert logos.main(["verify", "--out", str(out), SLUG]) == logos.EXIT_OK
        (out / f"{SLUG}.webp").unlink()
        assert logos.main(["verify", "--out", str(out), SLUG]) == logos.EXIT_FAILED

class test_default_out:
    def test_fetch_and_verify_share_one_default_from_a_subdirectory(self, tmp_path, monkeypatch):
        """`fetch` from a subdirectory then `verify` from another must address
        the same directory: both default to <repo_root>/brand/logos."""
        repo = make_repo(tmp_path / "app")
        (repo / "sub").mkdir()
        _no_env(monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        monkeypatch.chdir(repo / "sub")
        assert logos.main(["fetch", SLUG]) == logos.EXIT_OK
        assert (repo / "brand" / "logos" / f"{SLUG}.webp").is_file()
        monkeypatch.chdir(repo)
        assert logos.main(["verify", SLUG]) == logos.EXIT_OK

    def test_the_git_toplevel_is_the_default_repo_root(self, tmp_path, monkeypatch):
        repo = make_repo(tmp_path / "app")
        (repo / "deep" / "er").mkdir(parents = True)
        monkeypatch.chdir(repo / "deep" / "er")
        assert logos.resolve_repo_root(None) == repo.resolve()
        assert logos.default_out(repo.resolve()) == (repo.resolve() / "brand" / "logos")

    def test_outside_a_repository_the_cwd_is_the_repo_root(self, tmp_path, monkeypatch):
        plain = tmp_path / "plain"
        (plain / "sub").mkdir(parents = True)
        monkeypatch.chdir(plain / "sub")
        assert logos.resolve_repo_root(None) == (plain / "sub").resolve()

    def test_an_explicit_repo_root_wins(self, tmp_path):
        assert logos.resolve_repo_root(str(tmp_path)) == tmp_path.resolve()

class test_no_tracked_copy:
    @pytest.fixture()
    def repo(self, tmp_path):
        root = make_repo(tmp_path / "gitrepo")
        (root / "sub").mkdir(parents = True)
        return root

    def test_unignored_out_inside_a_repo_is_refused(self, repo, monkeypatch, capsys):
        _no_env(monkeypatch)
        out = repo / "assets" / "logos"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))  # the guard refuses first; the stub keeps the run offline even when a mutation removes that refusal
        rc = logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), SLUG])
        assert rc == logos.EXIT_FAILED
        assert "not ignored" in capsys.readouterr().err
        assert not out.exists()

    def test_an_absolute_out_into_a_repo_is_refused_even_when_the_cwd_is_not_one(self, tmp_path, monkeypatch, capsys):
        """cwd/--repo-root outside any repository, --out absolute inside one."""  # comment-gate-ok: states the fixture shape only (cwd and --repo-root both outside any repository, --out absolute inside one) and claims nothing a mutation could falsify
        monorepo = make_repo(tmp_path / "monorepo", gitignore = "target/\n")
        commit(monorepo)
        target_dir = monorepo / "brand" / "logos"
        plain = tmp_path / "plain"
        plain.mkdir()
        _no_env(monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        monkeypatch.chdir(plain)
        rc = logos.main(["fetch", "--out", str(target_dir), "--repo-root", ".", SLUG])
        assert rc == logos.EXIT_FAILED
        assert "not ignored" in capsys.readouterr().err
        assert not target_dir.exists()
        assert git(monorepo, "status", "--porcelain").stdout == ""

    def test_ignored_out_inside_a_repo_is_allowed(self, repo, monkeypatch, capsys):
        _no_env(monkeypatch)
        out = repo / "brand" / "logos"

        def stub(slug: str):
            return fake_webp(b"payload"), "network"

        monkeypatch.setattr(logos, "fetch_logo", stub)
        rc = logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), SLUG])
        assert rc == logos.EXIT_OK
        assert (out / f"{SLUG}.webp").is_file()

    def test_a_first_run_into_a_missing_out_dir_is_not_refused(self, repo, monkeypatch):
        """The most common shape: `--out .generated/logos`, gitignored, does not
        exist yet. Nothing is created before the decision, and the run is allowed.
        # MUT:order-swap - `refuse_tracked_out` asks the IGNORE question before the
        # index question; test_a_tracked_directory_is_refused_before_the_probe_question
        # reds (assert 'already tracked' in '...is not ignored...'). This pin stays
        # green under that swap on purpose: an ignored, UNTRACKED directory is
        # allowed by both orders, which is what makes it the control case.
        """
        _no_env(monkeypatch)
        (repo / ".gitignore").write_text("brand/logos/\n.generated/\n", encoding = "utf-8")
        out = repo / ".generated" / "logos"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), SLUG]) == logos.EXIT_OK
        assert (out / f"{SLUG}.webp").is_file()

    def test_an_existing_deep_out_is_refused_by_walking_up_to_the_repository(self, repo):
        """The walk itself is load bearing here: --out EXISTS and is a deeper
        subdirectory, so the walk starts at --out, and only going up reaches the
        .git that would receive the copy.
        # MUT:s1-1-nowalk - `enclosing_repo` stops walking up for `.git` ->
        this test red (assert None == PosixPath('.../gitrepo')).
        """
        out = repo / "a" / "b" / "c"
        out.mkdir(parents = True)
        assert logos.file_ancestor(out) == out  # the walk starts below the root
        assert logos.locate_out_repo(out) == (repo.resolve(), out.resolve())
        assert "not ignored" in (logos.refuse_tracked_out(out, False) or "")
        assert not (out / f"{SLUG}.webp").exists()

    def test_an_existing_deep_out_the_rule_ignores_is_allowed_by_the_same_walk(self, repo):
        """The other answer of that same walk: found the repository, and it
        ignores this directory, so nothing is refused."""
        out = repo / "brand" / "logos" / "nested"
        out.mkdir(parents = True)
        assert logos.locate_out_repo(out) == (repo.resolve(), out.resolve())
        assert logos.refuse_tracked_out(out, False) is None

    def test_a_missing_out_below_an_existing_subdirectory_still_finds_the_repository(self, repo):
        """Nothing of the --out path exists: the walk starts at the nearest
        existing ancestor (a subdirectory, not the root) and still finds it."""
        out = repo / "sub" / "nested" / "brand" / "logos"
        assert logos.file_ancestor(out) == (repo / "sub").resolve()
        assert logos.locate_out_repo(out) == (repo.resolve(), (repo / "sub").resolve())
        assert "not ignored" in (logos.refuse_tracked_out(out, False) or "")
        assert not out.exists()

    def test_a_tracked_directory_is_refused_even_with_a_slashless_pattern(self, repo):
        """`assets` (no trailing slash) leaves the tracked directory itself
        unignored, so asking about a file inside it would wrongly pass."""
        (repo / "assets" / "logos").mkdir(parents = True)
        assert logos.is_ignored(repo, repo / "assets" / "logos") is False
        assert logos.refuse_tracked_out(repo / "assets" / "logos", False) is not None

    def test_the_ignore_answer_is_stable_across_the_first_run(self, repo):
        """`brand/logos/` (a directory pattern) must read as ignored both before
        and after the directory exists, or the first build and the second
        disagree about the same path.
        # MUT:s2-fresh-dir - `exists = target.is_dir()` becomes `exists = True`
        -> the pre-creation half reds (assert False is True): git answers a
        directory pattern only for an existing directory, so the bare probe is
        "not ignored".
        """
        out = repo / "brand" / "logos"
        assert logos.is_ignored(repo, out) is True
        out.mkdir(parents = True)
        assert logos.is_ignored(repo, out) is True
        assert logos.is_ignored(repo, repo / "assets" / "logos") is False

    def test_a_tracked_out_is_refused_after_it_lands(self, repo, monkeypatch, capsys):
        """Without `--allow-tracked` a tracked `--out` is refused, even when an
        earlier run used the flag: the exception is per invocation.
        # MUT:s1-tracked - `refuse_tracked_out` drops `tracked_under` ->
        this test red (assert 'already tracked' ... 'not ignored').

        The refusal comes from the index question, which is asked first: after
        `git add -f assets` the directory is tracked, so the message is
        `already tracked`. Since this pin accepts either message, the order
        itself is pinned by test_a_tracked_directory_is_refused_before_the_probe_question,
        and the tracked-and-ignored shape by the pin below.
        """
        _no_env(monkeypatch)
        out = repo / "assets" / "logos"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), "--allow-tracked", SLUG]) == logos.EXIT_OK
        assert git(repo, "add", "-f", "assets").returncode == 0
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), SLUG]) == logos.EXIT_FAILED
        err = capsys.readouterr().err
        assert ("already tracked" in err) or ("not ignored" in err)

    def test_a_tracked_out_that_still_matches_an_ignore_rule_is_refused(self, repo):
        """The lead's three-step shape: a copy committed while the ignore rule
        was not in play, then the rule exists — tracked AND matched.

        No `--no-index` means `check-ignore` answers rc=1 for a tracked path, so
        for tracked-and-matched the *ignore* question alone would pass it; only
        the index check refuses this state (tracked-but-unignored is the other
        shape, refused by the ignore question itself). The pins below keep that
        state true at the moment of the decision instead of trusting the setup
        to have produced it.
        # MUT:s1-tracked - `refuse_tracked_out` drops `tracked_under` ->
        this test red (assert 'already tracked' in '...not ignored...').
        """
        out = repo / "brand" / "logos"  # the default `--out` shape, gitignored
        probe = out / f"{SLUG}.webp"

        # 1. a migration-era copy reaches the index
        out.mkdir(parents = True)
        probe.write_bytes(fake_webp(b"migration-era"))
        assert git(repo, "add", "-f", "brand/logos").returncode == 0
        commit(repo, "✨ A migration-era copy slipped in.")
        before = probe.read_bytes()
        index_before = git(repo, "ls-files", "--", "brand/logos").stdout
        assert index_before.strip()

        # 2. the state bare `check-ignore` hides, asserted before the decision:
        # the rule matches (--no-index shows it), yet the answer is "not ignored"
        assert git(repo, "check-ignore", "--no-index", "-q", "--", str(probe)).returncode == 0
        assert git(repo, "check-ignore", "-q", "--", str(probe)).returncode == 1

        # 3. fetch must refuse, changing neither bytes nor index
        assert logos.refuse_tracked_out(out, False) is not None
        assert "already tracked" in logos.refuse_tracked_out(out, False)
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), "--refresh", SLUG]) == logos.EXIT_FAILED
        assert (out / f"{SLUG}.webp").read_bytes() == before
        assert git(repo, "ls-files", "--", "brand/logos").stdout == index_before

    def test_a_relative_out_is_resolved_by_the_guard_itself(self, repo, monkeypatch):
        """The guard is module API, not just a CLI step: given a relative path
        it must still find the repository. An unresolved parent chain
        (`brand/logos` -> `brand` -> `.`) never meets a real `.git`, so the
        function would answer "outside every repository" and let a tracked path
        through.
        # MUT:s2-resolve - `locate_out_repo` walks from the unresolved argument
        # instead of resolving it first -> this test red (top is None).
        """
        monkeypatch.chdir(repo / "sub")
        out = Path("..") / "brand" / "logos"  # relative, pointing at the ignored default
        (repo / "brand" / "logos").mkdir(parents = True)
        top, start = logos.locate_out_repo(out)
        assert top == repo.resolve()
        assert start == (repo / "brand" / "logos").resolve()
        assert logos.refuse_tracked_out(out, False) is None

    def test_a_relative_unignored_out_is_still_refused(self, repo, monkeypatch):
        monkeypatch.chdir(repo / "sub")
        out = Path("..") / "assets" / "logos"
        assert "not ignored" in (logos.refuse_tracked_out(out, False) or "")

    def test_a_relative_tracked_out_is_refused(self, repo, monkeypatch):
        out = repo / "brand" / "logos"
        out.mkdir(parents = True)
        (out / "old.webp").write_bytes(fake_webp(b"old"))
        assert git(repo, "add", "-f", "brand/logos").returncode == 0
        monkeypatch.chdir(repo / "sub")
        assert "already tracked" in (logos.refuse_tracked_out(Path("..") / "brand" / "logos", False) or "")

    def test_a_tracked_directory_is_refused_before_the_probe_question(self, repo):
        """(b) the probe would name a file that does not exist yet; the index
        check still sees the tracked directory and refuses.
        # MUT:s1-tracked - `refuse_tracked_out` drops `tracked_under` ->
        this test red (assert 'already tracked' in '...not ignored...').
        """
        (repo / "assets" / "logos").mkdir(parents = True)
        (repo / "assets" / "logos" / "old.webp").write_bytes(fake_webp(b"old"))
        assert git(repo, "add", "-f", "assets").returncode == 0
        assert logos.tracked_under(repo, repo / "assets" / "logos") is True
        assert "already tracked" in logos.refuse_tracked_out(repo / "assets" / "logos", False)
        assert logos.refuse_tracked_out(repo / "assets" / "logos", True) is None

    def test_allow_tracked_is_the_visible_override(self, repo, monkeypatch):
        _no_env(monkeypatch)
        out = repo / "assets" / "logos"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), "--allow-tracked", SLUG]) == logos.EXIT_OK

    def test_no_repository_is_reported_and_allowed(self, tmp_path, monkeypatch, capsys):
        _no_env(monkeypatch)
        plain = tmp_path / "plain"
        plain.mkdir()
        out = plain / "out"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        rc = logos.main(["fetch", "--out", str(out), "--repo-root", str(plain), SLUG])
        assert rc == logos.EXIT_OK
        assert "outside every git repository" in capsys.readouterr().err

    def test_allow_tracked_writes_into_a_tracked_out_on_refresh(self, repo, monkeypatch, capsys):
        """`--allow-tracked` is the explicit exception to `refs keep no copy`:
        with it, BOTH questions pass and the bytes land in a tracked `--out`.
        Without it the same command is refused (`already tracked`).
        # MUT:allow-bypass - move the `if allow_tracked: return None` guard
        below the `tracked_under` question, so the index question refuses first
        again -> this test red (assert 1 == 0, where 1 = main([... '--allow-tracked'
        ...]) and 0 = logos.EXIT_OK): the refresh of a tracked --out is refused.
        """
        _no_env(monkeypatch)
        out = repo / "brand" / "logos"  # gitignored, and made tracked below
        payload = fake_webp(b"payload")
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (payload, "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), "--allow-tracked", SLUG]) == logos.EXIT_OK
        assert git(repo, "add", "-f", "brand/logos").returncode == 0
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), SLUG]) == logos.EXIT_FAILED
        assert "already tracked" in capsys.readouterr().err
        fresh = fake_webp(b"from-the-live-checkout")
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fresh, "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), "--allow-tracked", "--refresh", SLUG]) == logos.EXIT_OK
        assert (out / f"{SLUG}.webp").read_bytes() == fresh
        assert git(repo, "ls-files", "--", "brand/logos").stdout.strip()

    def test_verify_applies_the_same_admission_rule(self, repo, monkeypatch, capsys):
        """`verify` must not certify a copy that `fetch` would refuse.
        # MUT:verify-skips-guard - the verify path stops calling
        `refuse_tracked_out` -> this test red (assert 0 == 1): verify answers 0
        for the `assets/logos` copy that fetch refuses.
        """
        _no_env(monkeypatch)
        out = repo / "assets" / "logos"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(repo), "--allow-tracked", SLUG]) == logos.EXIT_OK
        assert logos.main(["verify", "--out", str(out), "--repo-root", str(repo), SLUG]) == logos.EXIT_FAILED
        assert "not ignored" in capsys.readouterr().err
        assert logos.main(["verify", "--out", str(out), "--repo-root", str(repo), "--allow-tracked", SLUG]) == logos.EXIT_OK

class test_concurrency:
    def test_two_processes_fetching_one_out_leave_lock_and_disk_agreeing(self, tmp_path):
        """Without the guard, two writers interleave logo bytes and lock entries
        and leave them permanently disagreeing (last writer wins per file)."""
        out = tmp_path / "out"
        root = tmp_path / "repo"
        root.mkdir()
        worker = tmp_path / "worker.py"
        worker.write_text(WORKER, encoding = "utf-8")
        src = str(Path(logos.__file__).resolve().parent.parent.parent)
        env = {**os.environ, logos.LOGOS_ENV_VAR: ""}
        argv = [sys.executable, str(worker), str(out)]
        procs = [subprocess.Popen([*argv, tag, src], env = env) for tag in ("aaa", "bbb", "ccc")]

        for p in procs:
            assert p.wait(timeout = 120) == 0

        lock = json.loads((out / logos.LOCK_NAME).read_text(encoding = "utf-8"))["logos"][SLUG]
        on_disk = hashlib.sha256((out / f"{SLUG}.webp").read_bytes()).hexdigest()
        assert lock["sha256"] == on_disk
        assert [r.status for r in logos.run_verify(out, [SLUG])] == ["ok"]

class test_mutual_exclusion:
    """The observable contract of the mutex: a second `fetch` must neither write
    nor finish while another holder owns the lock.

    Racing writers would not prove that: measured with the flock removed, the
    three children still finished one at a time (they serialised by luck), so the
    race is not something a test can lean on. The test plays the other holder itself
    instead: it takes the tool's own lock file with an exclusive `flock`, starts
    a real `fetch` in a child process (flock is per open file description, so an
    in-process thread would not contend), asserts both halves while holding
    (nothing on disk, the child still blocked), then releases and asserts the
    run completes.
    # MUT:s2-2-noflock - `out_guard` drops `fcntl.flock` ->
    test_a_second_fetch_waits_while_the_lock_is_held red ("wrote while another
    holder had the lock" / "did not block"), which is also how the paragraph
    above was measured.
    """

    #: Far above the child's start-up cost, far below any CI timeout.
    HOLD_SECONDS = 1.5

    @pytest.fixture()
    def sibling(self, tmp_path):
        site = make_repo(tmp_path / logos.LOGOS_REPO, gitignore = None)
        (site / "res" / "logos").mkdir(parents = True)
        (site / "res" / "logos" / f"{SLUG}.webp").write_bytes(fake_webp(b"held"))
        commit(site)
        return site

    def _spawn(self, out: Path, repo_root: Path, sibling: Path, *extra: str) -> subprocess.Popen:
        src = str(Path(logos.__file__).resolve().parent.parent.parent)
        # `--repo-root` is explicit: the child's cwd is this checkout, and the
        # sibling probe must look beside the fixture, not beside the test.
        argv = [sys.executable, "-c", CLI_CHILD, str(out), str(repo_root), src, *extra, "--out", str(out), "--repo-root", str(repo_root)]
        return subprocess.Popen(argv, stdout = subprocess.PIPE, stderr = subprocess.PIPE, text = True, env = {**os.environ, logos.LOGOS_ENV_VAR: str(sibling)})

    @pytest.mark.skipif(fcntl is None, reason = "flock is POSIX-only")
    def test_a_second_fetch_waits_while_the_lock_is_held(self, tmp_path, sibling):
        out = tmp_path / "out"
        out.mkdir()
        guard = out / logos.GUARD_NAME  # the tool's own lock file, same name
        guard.touch()
        proc = None

        with guard.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # this test is the other writer
            proc = self._spawn(out, tmp_path / "repo", sibling, "fetch", SLUG)
            time.sleep(self.HOLD_SECONDS)
            assert not (out / f"{SLUG}.webp").exists(), "wrote while another holder had the lock"
            assert proc.poll() is None, "fetch did not block on the lock"
            fcntl.flock(held, fcntl.LOCK_UN)

        rc = proc.wait(timeout = 60)
        assert rc == logos.EXIT_OK, proc.stderr.read() if proc.stderr else ""
        assert (out / f"{SLUG}.webp").is_file()

    @pytest.mark.skipif(fcntl is None, reason = "flock is POSIX-only")
    def test_verify_waits_while_a_fetch_holds_the_lock(self, tmp_path, sibling):
        """`verify` takes the shared side, so it must wait out a writer."""
        out = tmp_path / "out"
        out.mkdir()
        guard = out / logos.GUARD_NAME
        guard.touch()
        (out / f"{SLUG}.webp").write_bytes(fake_webp(b"held"))
        (out / logos.LOCK_NAME).write_text(json.dumps({"schema": logos.LOCK_SCHEMA, "logos": {SLUG: {"file": f"{SLUG}.webp", "sha256": hashlib.sha256(fake_webp(b"held")).hexdigest(), "bytes": len(fake_webp(b"held")), "source": "sibling", "fetched_at": "2026-12-03T00:00:00Z"}}}), encoding = "utf-8")

        with guard.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            proc = self._spawn(out, tmp_path / "repo", sibling, "verify", SLUG)
            time.sleep(self.HOLD_SECONDS)
            assert proc.poll() is None, "verify did not block on the shared lock"
            fcntl.flock(held, fcntl.LOCK_UN)

        assert proc.wait(timeout = 60) == logos.EXIT_OK

class test_sibling_provenance:
    def _logos_repo(self, tmp_path, branch: str = "main", dirty: bool = False) -> Path:
        site = make_repo(tmp_path / logos.LOGOS_REPO, branch = branch, gitignore = None)
        (site / "res" / "logos").mkdir(parents = True)
        (site / "res" / "logos" / f"{SLUG}.webp").write_bytes(fake_webp(b"committed"))
        commit(site)

        if dirty:
            (site / "res" / "logos" / f"{SLUG}.webp").write_bytes(fake_webp(b"edited"))

        return site

    def test_the_lock_records_the_sibling_branch_and_head(self, tmp_path, monkeypatch):
        site = self._logos_repo(tmp_path)
        _no_env(monkeypatch)
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(site))
        out = tmp_path / "out"
        results = logos.run_fetch(out, [SLUG], tmp_path / "repo", fetcher = lambda slug: (_ for _ in ()).throw(AssertionError("network")))
        assert results[0].source == "sibling"
        entry = json.loads((out / logos.LOCK_NAME).read_text(encoding = "utf-8"))["logos"][SLUG]
        assert entry["sibling"]["branch"] == "main"
        assert entry["sibling"]["head"] == git(site, "rev-parse", "HEAD").stdout.strip()

    def test_a_side_branch_warns(self, tmp_path, monkeypatch, capsys):
        site = self._logos_repo(tmp_path, branch = "logo-r8-swap")
        _no_env(monkeypatch)
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(site))
        logos.run_fetch(tmp_path / "out", [SLUG], tmp_path / "repo", fetcher = lambda slug: (_ for _ in ()).throw(AssertionError("network")))
        err = capsys.readouterr().err
        assert "not 'main'" in err
        assert "logo-r8-swap" in err

    def test_main_and_clean_warns_about_nothing(self, tmp_path, monkeypatch, capsys):
        site = self._logos_repo(tmp_path)
        _no_env(monkeypatch)
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(site))
        logos.run_fetch(tmp_path / "out", [SLUG], tmp_path / "repo", fetcher = lambda slug: (_ for _ in ()).throw(AssertionError("network")))
        assert "not 'main'" not in capsys.readouterr().err

    def test_uncommitted_logo_changes_warn(self, tmp_path, monkeypatch, capsys):
        site = self._logos_repo(tmp_path, dirty = True)
        _no_env(monkeypatch)
        monkeypatch.setenv(logos.LOGOS_ENV_VAR, str(site))
        logos.run_fetch(tmp_path / "out", [SLUG], tmp_path / "repo", fetcher = lambda slug: (_ for _ in ()).throw(AssertionError("network")))
        assert "uncommitted changes" in capsys.readouterr().err

class test_platform_and_modes:
    def test_a_platform_without_fcntl_says_so(self, tmp_path, monkeypatch, capsys):
        """Silent degradation would leave two builds racing with no trace."""
        monkeypatch.setattr(logos, "fcntl", None)
        held = logos.out_guard(tmp_path / "out", exclusive = True)
        held.__enter__()
        held.__exit__(None, None, None)
        err = capsys.readouterr().err
        assert "running unlocked" in err
        assert "no fcntl" in err

    def test_the_logo_and_the_lock_are_readable_files(self, tmp_path, monkeypatch):
        """`mkstemp` hands out 0600; the build's own artifacts must not stay
        private to one uid."""
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        umask = os.umask(0)
        os.umask(umask)
        expected = (0o644 & ~umask) & 0o777
        assert ((out / f"{SLUG}.webp").stat().st_mode & 0o777) == expected
        assert ((out / logos.LOCK_NAME).stat().st_mode & 0o777) == expected

class test_reports:
    def test_outside_a_repository_says_it_once_without_a_self_ancestor(self, tmp_path, monkeypatch, capsys):
        """One line, and no "nearest existing ancestor <itself>" when --out exists."""
        _no_env(monkeypatch)
        out = tmp_path / "out"
        out.mkdir()
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(tmp_path), SLUG]) == logos.EXIT_OK
        err = capsys.readouterr().err
        assert err.count("outside every git repository") == 1
        assert "nearest existing ancestor" not in err

    def test_a_missing_out_reports_where_the_walk_started(self, tmp_path, monkeypatch, capsys):
        _no_env(monkeypatch)
        out = tmp_path / "not-yet" / "out"
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))
        assert logos.main(["fetch", "--out", str(out), "--repo-root", str(tmp_path), SLUG]) == logos.EXIT_OK
        err = capsys.readouterr().err
        assert err.count("outside every git repository") == 1
        assert "nearest existing ancestor" in err

class test_atomic_writes:
    def test_a_failed_fetch_leaves_no_partial_file(self, tmp_path, monkeypatch):
        out, results, _, _ = _fetch(tmp_path, [SLUG], monkeypatch, fetcher = lambda slug: (b"<html>404</html>", "network"))
        assert results[0].status == "failed"
        assert list(out.glob("*.webp")) == []
        assert list(out.glob("*.tmp")) == []

    def test_a_write_failure_leaves_no_temp_file(self, tmp_path, monkeypatch):
        out = tmp_path / "out"
        out.mkdir()
        target = out / f"{SLUG}.webp"

        def explode(src, dst, *args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(logos.os, "replace", explode)
        root = tmp_path / "repo"
        root.mkdir()
        _no_env(monkeypatch)
        results = logos.run_fetch(out, [SLUG], root, fetcher = lambda slug: (fake_webp(), "network"))
        assert [r.status for r in results] == ["failed"]
        assert "disk full" in results[0].detail
        assert sorted(p.name for p in out.iterdir()) == [logos.GUARD_NAME]  # only the mutex
        assert not target.exists()

    def test_the_lock_is_written_atomically_too(self, tmp_path, monkeypatch):
        out, _, _, _ = _fetch(tmp_path, [SLUG], monkeypatch)
        assert not list(out.glob(f".{logos.LOCK_NAME}.*.tmp"))
        document = json.loads((out / logos.LOCK_NAME).read_text(encoding = "utf-8"))
        assert document["schema"] == logos.LOCK_SCHEMA

class test_cli:
    def test_usage_errors_exit_2(self, capsys):
        with pytest.raises(SystemExit) as excinfo:
            logos.main([])

        assert excinfo.value.code == logos.EXIT_USAGE

    def _wedge(self, tmp_path, monkeypatch) -> tuple:
        """A fault the per-slug path does not classify (a programming error, not
        # MUT:s3-4-exit2 - internal errors return EXIT_USAGE ->
        test_an_internal_error_exits_3_without_a_traceback red (assert 2 == 3).

        an I/O refusal) has to leave as 3, not as a crash or a false rc 1."""
        root = tmp_path / "repo"
        root.mkdir()
        out = tmp_path / "out"

        def explode(path, data):
            raise RuntimeError("lock bookkeeping exploded")

        _no_env(monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(), "network"))
        monkeypatch.setattr(logos, "write_atomic", explode)
        return root, out

    def test_an_internal_error_exits_3_without_a_traceback(self, tmp_path, monkeypatch, capsys):
        root, out = self._wedge(tmp_path, monkeypatch)
        rc = logos.main(["fetch", "--out", str(out), "--allow-tracked", "--repo-root", str(root), SLUG])
        err = capsys.readouterr().err
        assert rc == logos.EXIT_INTERNAL == 3
        assert "internal:" in err
        assert "Traceback" not in err

    def test_verbose_prints_the_traceback(self, tmp_path, monkeypatch, capsys):
        root, out = self._wedge(tmp_path, monkeypatch)
        assert logos.main(["--verbose", "fetch", "--out", str(out), "--allow-tracked", "--repo-root", str(root), SLUG]) == logos.EXIT_INTERNAL
        assert "Traceback" in capsys.readouterr().err

    def test_the_verbose_traceback_is_scrubbed_too(self, tmp_path, monkeypatch, capsys):
        """A traceback quotes the exception text, so it carries the same URL —
        and the same proxy userinfo — as any other stderr line."""
        root = tmp_path / "repo"
        root.mkdir()
        out = tmp_path / "out"
        _no_env(monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(b"payload"), "network"))

        def explode(path, data):
            raise RuntimeError(f"bookkeeping blew up while writing {PROXY}")

        monkeypatch.setattr(logos, "write_atomic", explode)
        assert logos.main(["--verbose", "fetch", "--out", str(out), "--allow-tracked", "--repo-root", str(root), SLUG]) == logos.EXIT_INTERNAL
        err = capsys.readouterr().err
        assert "Traceback" in err
        assert "bookkeeping blew up" in err
        assert "S3CRETPROXYTOKEN" not in err

    def test_the_debug_environment_variable_does_the_same(self, tmp_path, monkeypatch, capsys):
        root, out = self._wedge(tmp_path, monkeypatch)
        monkeypatch.setenv(logos.DEBUG_ENV, "1")
        assert logos.main(["fetch", "--out", str(out), "--allow-tracked", "--repo-root", str(root), SLUG]) == logos.EXIT_INTERNAL
        assert "Traceback" in capsys.readouterr().err

    def test_a_bad_out_path_is_a_failed_slug_not_a_traceback(self, tmp_path, monkeypatch, capsys):
        """A parent that is a file makes the write fail per slug (rc 1), not crash."""
        root = tmp_path / "repo"
        root.mkdir()
        blocker = tmp_path / "blocker"
        blocker.write_text("i am a file", encoding = "utf-8")
        _no_env(monkeypatch)
        monkeypatch.setattr(logos, "fetch_logo", lambda slug: (fake_webp(), "network"))
        rc = logos.main(["fetch", "--out", str(blocker / "out"), "--allow-tracked", "--repo-root", str(root), SLUG])
        err = capsys.readouterr().err
        assert rc == logos.EXIT_FAILED
        assert "failed" in err
        assert "Traceback" not in err
