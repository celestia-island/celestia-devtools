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

PREAMBLE = 'CARGO_MIRROR_NAME=' + '"${CARGO_MIRROR:-}"' + '; CARGO_MIRROR_URL=' + '"sparse+https://rsproxy.cn/index/"' + '; '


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
        ["bash", "-c", PREAMBLE + fn.group(0) + "; want_cargo"],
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
