#!/usr/bin/env python3
"""Tests for ``lint.secret_leak_scan``."""

from __future__ import annotations
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from celestia_devtools.lint import secret_leak_scan as sls

MODULE = Path(sls.__file__)
EXPECTED_SELFTEST_ASSERTIONS = 62

def test_selftest_passes():
    proc = subprocess.run([sys.executable, str(MODULE), "--selftest"], capture_output = True, text = True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    m = re.search(r"(\d+)/(\d+) passed", proc.stdout)
    assert m and (m.group(1) == m.group(2)), proc.stdout
    # drift pin: bump EXPECTED_SELFTEST_ASSERTIONS when the selftest grows
    assert int(m.group(1)) == EXPECTED_SELFTEST_ASSERTIONS, f"selftest has {m.group(1)} assertions, pin says {EXPECTED_SELFTEST_ASSERTIONS}"

def test_help_lists_every_subcommand():
    proc = subprocess.run([sys.executable, str(MODULE), "--help"], capture_output = True, text = True)
    assert proc.returncode == 0

    for name in ("register", "scan", "list", "remove"):
        assert name in proc.stdout

def test_fingerprint_is_stable_and_discriminating():
    assert sls.fingerprint(b"probeTokenAlpha9") == sls.fingerprint(b"probeTokenAlpha9")
    assert sls.fingerprint(b"probeTokenAlpha9") != sls.fingerprint(b"probeTokenAlphA9")

def test_prefix_fingerprint_covers_only_the_prefix():
    assert sls.fingerprint(b"probeTokenAlphaX", 10) == sls.fingerprint(b"probeTokenAlpha9", 10)
    assert sls.fingerprint(b"probeTokenBeta99", 11) != sls.fingerprint(b"probeTokenAlpha9", 11)

# MUT:table-mode - dropping the chmod(0o600) in save_table reds the mode assertion below
# MUT:wiring-rc - making cli.main swallow entry()'s rc (e.g. `entry(); return 0`)
# reds both arms of the differential below. Tree-bound by design: conftest
# rebinds PYTHONPATH to this checkout, so the pin guards edits in THIS tree.
def test_command_wiring_propagates_exit_codes(tmp_path):
    """The COMMANDS spelling (`python -m celestia_devtools secret-leak-scan`) is
    the shipped entry point; its rc must equal the file-path entry's rc (1 on a
    leak, 0 clean)."""
    table = tmp_path / "t.json"
    secret = b"probeTokenAlpha9"
    subprocess.run([sys.executable, str(MODULE), "register", "--label", "wiring", "--table", str(table)], input = secret, capture_output = True, check = True)
    leaky = tmp_path / "leaky.md"
    leaky.write_text("root was probeTokenAlpha9 here\n", encoding = "utf-8")
    clean = tmp_path / "clean.md"
    clean.write_text("nothing to see\n", encoding = "utf-8")

    env = dict(os.environ)
    src = str(MODULE.parents[2])
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    for target in (leaky, clean):
        expected = 1 if target is leaky else 0
        via_file = subprocess.run([sys.executable, str(MODULE), "scan", str(target), "--table", str(table)], capture_output = True, env = env)
        via_commands = subprocess.run([sys.executable, "-m", "celestia_devtools", "secret-leak-scan", "scan", str(target), "--table", str(table)], capture_output = True, env = env)
        assert via_file.returncode == expected, (target, via_file.returncode, via_file.stderr)
        assert via_commands.returncode == expected, (target, via_commands.returncode, via_commands.stderr)
        out = (via_commands.stdout + via_commands.stderr).decode("utf-8", "replace")
        assert secret.decode() not in out

def test_register_writes_fingerprint_and_no_plaintext(tmp_path):
    table = tmp_path / "secret-table.json"
    proc = subprocess.run([sys.executable, str(MODULE), "register", "--label", "unit", "--table", str(table)], input = b"probeTokenAlpha9\n", capture_output = True)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    raw = table.read_text(encoding = "utf-8")
    assert "probeTokenAlpha9" not in raw
    payload = json.loads(raw)
    assert payload["entries"][0]["fp"] == sls.fingerprint(b"probeTokenAlpha9")
    assert (table.stat().st_mode & 0o777) == 0o600

def test_scan_reports_hit_without_echoing_the_secret(tmp_path):
    table = tmp_path / "secret-table.json"
    subprocess.run([sys.executable, str(MODULE), "register", "--label", "unit", "--table", str(table)], input = b"probeTokenAlpha9\n", capture_output = True, check = True)
    target = tmp_path / "notes.md"
    target.write_text("root was probeTokenAlpha9 here\n", encoding = "utf-8")
    proc = subprocess.run([sys.executable, str(MODULE), "scan", str(target), "--table", str(table)], capture_output = True, text = True)
    assert proc.returncode == 1
    assert ("unit" in proc.stdout) and ("notes.md:1" in proc.stdout)
    assert "probeTokenAlpha9" not in (proc.stdout + proc.stderr)
