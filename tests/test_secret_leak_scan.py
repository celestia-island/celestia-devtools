#!/usr/bin/env python3
"""Tests for ``lint.secret_leak_scan``."""

from __future__ import annotations
import json
import re
import subprocess
import sys
from pathlib import Path
from celestia_devtools.lint import secret_leak_scan as sls

MODULE = Path(sls.__file__)

def test_selftest_passes():
    proc = subprocess.run([sys.executable, str(MODULE), "--selftest"], capture_output = True, text = True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert re.search(r"(\d+)/\1 passed", proc.stdout), proc.stdout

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
