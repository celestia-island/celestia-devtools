"""The CI VM bootstrap must bake crates.io direct by default.

2026-12-26: the fleet's ``~/.cargo/config.toml`` went back to crates.io direct
after rsproxy.cn flapped 504 for a day. The bootstrap script still baked the
rsproxy source replacement, so any VM reverted to its baseline snapshot would
silently reinstate the mirror. The generator is pinned here AS OUTPUT: a
default run writes no ``replace-with`` at all; ``CARGO_MIRROR=rsproxy`` is the
only opt-in.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "ci-fleet" / "vm-runner-bootstrap.sh"



def _script_url() -> str:
    # The mirror URL comes from the SCRIPT, never from a copy here, so the
    # opt-in test cannot pass against a stale constant. MUT: M-URL-COPY — a
    # bogus URL in the script reds test_mirror_is_opt_in.
    source = SCRIPT.read_text(encoding="utf-8")
    m = re.search(r'^CARGO_MIRROR_URL="([^"]+)"', source, re.M)
    assert m, "CARGO_MIRROR_URL not found in the script"
    return m.group(1)


def _preamble() -> str:
    return 'CARGO_MIRROR_NAME=' + '"${CARGO_MIRROR:-}"' + '; CARGO_MIRROR_URL="' + _script_url() + '"; '


def _generate(mirror: str | None) -> str:
    # Run the script's own want_cargo() in isolation so the pin follows the
    # real generator, not a copy of it.
    source = SCRIPT.read_text(encoding="utf-8")
    fn = re.search(r"^want_cargo\(\) \{.*?^\}", source, re.S | re.M)
    assert fn, "want_cargo() not found"
    env = {"PATH": "/usr/bin:/bin"}
    if mirror:
        env["CARGO_MIRROR"] = mirror
    proc = subprocess.run(
        ["bash", "-c", _preamble() + fn.group(0) + "; want_cargo"],
        env=env, capture_output=True, text=True, check=True, timeout=20,
    )
    return proc.stdout


def test_default_bakes_crates_io_direct():
    out = _generate(None)
    assert "replace-with" not in out, out
    assert "[source.rsproxy]" not in out, out
    assert "[net]" in out and "git-fetch-with-cli = true" in out


def test_mirror_is_opt_in():
    out = _generate("rsproxy")
    assert 'replace-with = ' + '"rsproxy"' in out
    assert "[source.rsproxy]" in out
    assert "sparse+https://rsproxy.cn/index/" in out


def test_script_declares_the_empty_default():
    # The variable itself defaults to empty so the fleet never re-bakes a
    # mirror by accident. MUT: M-DEFAULT-MIRROR — setting the default to
    # "rsproxy" reds this assertion.
    source = SCRIPT.read_text(encoding="utf-8")
    assert 'CARGO_MIRROR_NAME=' + '"${CARGO_MIRROR:-}"' in source


def _section_one() -> str:
    # The script's own section 1 (cargo), stopped before it touches
    # ~/.gitconfig or ssh.
    source = SCRIPT.read_text(encoding="utf-8")
    cut = source.index("# ── 2. internal linkage")
    return source[:cut] + "\nexit 0\n"


def _run_section_one(home: Path, check: bool, mirror: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    if mirror:
        env["CARGO_MIRROR"] = mirror
    # `$0` is the script name, so `--check` goes in the position after it.
    argv = ["bash", "-c", _section_one(), "bootstrap"] + (["--check"] if check else [])
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)


def _home_with(tmp_path: Path, config: str | None) -> Path:
    home = tmp_path / "home"
    (home / ".cargo").mkdir(parents=True)
    if config is not None:
        (home / ".cargo" / "config.toml").write_text(config, encoding="utf-8")
    return home


STALE = (
    "[source.crates-io]\nreplace-with = \"rsproxy\"\n\n"
    "[source.rsproxy]\nregistry = \"sparse+https://rsproxy.cn/index/\"\n"
)


def test_check_reports_drift_on_a_stale_mirror_config(tmp_path: Path):
    # The default mode must READ a leftover rsproxy config as drift. The first
    # cut keyed the marker on the URL unconditionally and answered `[ok]` here,
    # so a reverted VM would have kept the dead mirror forever. MUT:
    # M-MARKER-URL — keying the marker on $CARGO_MIRROR_URL regardless of mode
    # reds this.
    home = _home_with(tmp_path, STALE)
    proc = _run_section_one(home, check=True)
    # The script turns `drift` into exit 1 only at its very end (after the
    # ssh section); section 1 alone must at least SAY it. MUT: M-MARKER-URL
    # — keying the marker on the URL reds the `[warn]` into an `[ok]`.
    assert "[warn]" in proc.stdout and "is not on crates.io direct" in proc.stdout, proc.stdout
    assert "already on" not in proc.stdout, proc.stdout


def test_check_is_quiet_on_a_healthy_direct_config(tmp_path: Path):
    home = _home_with(tmp_path, _generate(None))
    proc = _run_section_one(home, check=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "already on crates.io direct" in proc.stdout, proc.stdout


def test_apply_repairs_a_stale_mirror_config_and_is_idempotent(tmp_path: Path):
    home = _home_with(tmp_path, STALE)
    proc = _run_section_one(home, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    cfg = home / ".cargo" / "config.toml"
    after = cfg.read_text(encoding="utf-8")
    assert "replace-with" not in after, after
    assert "crates.io direct (no source replacement)" in after, after
    # A second pass finds nothing to do. MUT: M-MARKER-URL reds this too —
    # the URL-keyed marker never matched the direct file.
    proc2 = _run_section_one(home, check=True)
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    assert "already on crates.io direct" in proc2.stdout, proc2.stdout


def test_direct_mode_reads_a_smuggled_replace_with_as_drift(tmp_path: Path):
    # The opt-in flag exists so a mirror can be re-added; a file that keeps the
    # direct comment but carries a `replace-with` must not read as healthy.
    # MUT: M-MARKER-ONLY — dropping the `replace-with` exclusion reds this.
    smuggled = _generate(None) + '[source.crates-io]\nreplace-with = "tuna"\n'
    home = _home_with(tmp_path, smuggled)
    proc = _run_section_one(home, check=True)
    assert "is not on crates.io direct" in proc.stdout, proc.stdout
    assert "already on" not in proc.stdout, proc.stdout


def test_unknown_mirror_name_exits_two(tmp_path: Path):
    home = _home_with(tmp_path, None)
    proc = _run_section_one(home, check=True, mirror="tuna")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "unknown CARGO_MIRROR" in proc.stderr, proc.stderr
