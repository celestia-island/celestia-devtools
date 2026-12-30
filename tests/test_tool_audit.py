"""Tests for the tool-exemption audit (lint/tool_audit.py, SR-32)."""

from __future__ import annotations
import inspect
import json
import subprocess
import pytest
from pathlib import Path
from celestia_devtools.lint.tool_audit import load_ledger, main, selftest, tool_audit_error
from celestia_devtools.lint import tool_audit

BEGIN = "<!-- tool-audit:begin -->"
END = "<!-- tool-audit:end -->"

#: The report schema, pinned in one place: the success payload and the error
#: payload must carry exactly these keys, or a consumer cannot parse one shape.
REPORT_KEYS = {"workspace", "ledger", "repositories", "checked", "exempted", "baselined", "skipped", "script_files", "module_files", "findings", "baseline", "baseline_stale", "baseline_pruned", "source_pending_by_repo", "errors", "ok"}

def write_ledger(workspace: Path, toml_body: str) -> Path:
    ledger_dir = workspace / "_ledger"
    ledger_dir.mkdir(parents = True, exist_ok = True)
    ledger = ledger_dir / "tool-exemptions.md"
    ledger.write_text("# Tool exemptions\n\n%s\n```toml\n%s\n```\n%s\n" % (BEGIN, toml_body, END), encoding = "utf-8")
    return ledger

def make_repo(workspace: Path, name: str, files: dict) -> Path:
    repo = workspace / name
    repo.mkdir(parents = True, exist_ok = True)

    for relative, content in files.items():
        target = repo / relative
        target.parent.mkdir(parents = True, exist_ok = True)
        target.write_text(content, encoding = "utf-8")

    subprocess.run(["git", "init", "-q"], cwd = repo, check = True)
    subprocess.run(["git", "add", "-A"], cwd = repo, check = True)
    return repo

def workspace_with(tmp_path: Path, body: str) -> Path:
    write_ledger(tmp_path, body)
    return tmp_path

def test_registered_exact_path_passes(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/tools/run.sh" = "installer"\n')
    make_repo(workspace, "app", {"tools/run.sh": "#!/bin/sh\necho hi\n"})
    assert main([str(workspace)]) == 0
    captured = capsys.readouterr()
    assert "1 file(s) across 1 repositories — 1 script(s) + 0 module(s) in scope" in captured.err

def test_unregistered_script_fails(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/tools/other.sh" = "installer"\n')
    make_repo(workspace, "app", {"tools/run.sh": "#!/bin/sh\necho hi\n"})
    assert main([str(workspace)]) == 1
    captured = capsys.readouterr()
    assert "app/tools/run.sh: unregistered .sh script" in captured.err

def test_glob_pattern_registers_a_tree(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/scripts/*.sh" = "rootfs build"\n')
    make_repo(workspace, "app", {"scripts/a.sh": "x\n", "scripts/nested/b.sh": "x\n"})
    assert main([str(workspace)]) == 0

def test_ps1_glob_registers_windows_scripts(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"*.ps1" = "Windows-only"\n')
    make_repo(workspace, "app", {"install.ps1": "Write-Host hi\n"})
    assert main([str(workspace)]) == 0

def test_frozen_repository_is_exempt(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt_repos]\nkei = "frozen repository"\n')
    make_repo(workspace, "kei", {"kernel/tools/a.sh": "x\n", "tools/b.sh": "x\n"})
    assert main([str(workspace)]) == 0

def test_missing_ledger_fails_closed(tmp_path, capsys):
    make_repo(tmp_path, "app", {"a.sh": "x\n"})
    assert main([str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "ledger not found" in captured.err

def test_corrupt_toml_fails_closed(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt\n"a.sh" = "x"\n')
    make_repo(workspace, "app", {"a.sh": "x\n"})

    # The parser must RAISE, not print-and-return an empty table (R1 m4: the CLI
    # assertion alone cannot distinguish the two, so pin the contract directly).
    with pytest.raises(tool_audit_error, match = "not valid TOML"):
        load_ledger(workspace / "_ledger" / "tool-exemptions.md")

    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "not valid TOML" in captured.err

def test_empty_block_fails_closed(tmp_path, capsys):
    workspace = workspace_with(tmp_path, "")
    make_repo(workspace, "app", {"a.sh": "x\n"})
    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "declares nothing" in captured.err

def test_reason_is_required(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"a.sh" = "   "\n')
    make_repo(workspace, "app", {"a.sh": "x\n"})
    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "has no reason" in captured.err

def test_workspace_without_repositories_fails_closed(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"a.sh" = "x"\n')
    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "nothing to audit" in captured.err

def test_untracked_script_is_ignored(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/tracked.sh" = "installer"\n')
    repo = make_repo(workspace, "app", {"tracked.sh": "x\n"})
    (repo / "generated.sh").write_text("x\n", encoding = "utf-8")
    assert main([str(workspace)]) == 0

def test_extensionless_script_is_out_of_scope(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/README.md" = "placeholder"\n')
    make_repo(workspace, "app", {"office-render": "#!/bin/sh\nx\n"})
    assert main([str(workspace)]) == 0

def test_json_report(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/ok.sh" = "installer"\n')
    make_repo(workspace, "app", {"ok.sh": "x\n", "bad.sh": "x\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["repositories"] == 1
    assert payload["checked"] == 2
    assert payload["exempted"] == 1
    assert payload["findings"] == [{"path": "app/bad.sh", "repo": "app", "kind": ".sh", "rule": "script-source"}]

def test_warn_only_exits_zero(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/ok.sh" = "installer"\n')
    make_repo(workspace, "app", {"bad.sh": "x\n"})
    assert main([str(workspace), "--warn-only"]) == 0

def test_ledger_override(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/ok.sh" = "installer"\n')
    make_repo(workspace, "app", {"ok.sh": "x\n"})
    other = tmp_path / "other-ledger.md"
    other.write_text("%s\n```toml\n[exempt_repos]\napp = 'all'\n```\n%s\n" % (BEGIN, END), encoding = 'utf-8')
    assert main([str(workspace), "--ledger", str(other)]) == 0

def test_workspace_tools_are_scanned(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_repo(workspace, "app", {"a.sh": "x\n"})
    tools = workspace / "_tools"
    tools.mkdir()
    (tools / "rogue.sh").write_text("x\n", encoding = "utf-8")
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert {"path": "_tools/rogue.sh", "repo": "_tools", "kind": ".sh", "rule": "script-source"} in payload["findings"]

def test_workspace_tools_glob_registration(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"_tools/*.sh" = "workspace shim"\n')
    tools = workspace / "_tools"
    tools.mkdir()
    (tools / "registered.sh").write_text("x\n", encoding = "utf-8")
    assert main([str(workspace)]) == 0

def test_extensionless_hooks_are_out_of_scope(tmp_path):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_repo(workspace, "app", {"a.sh": "x\n"})
    hooks = workspace / "_hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nx\n", encoding = "utf-8")
    assert main([str(workspace)]) == 0

def test_git_timeout_is_a_gate_error(tmp_path, monkeypatch, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "x"\n')
    make_repo(workspace, "app", {"a.sh": "x\n"})

    def explode(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd = "git", timeout = 1)

    monkeypatch.setattr(subprocess, "run", explode)
    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "timed out" in captured.err

def test_json_error_payload_has_the_full_schema(tmp_path, capsys):
    make_repo(tmp_path, "app", {"a.sh": "x\n"})

    for argv in ([str(tmp_path), "--json"], [str(tmp_path / "missing"), "--json"]):
        assert main(argv) == 2
        payload = json.loads(capsys.readouterr().out)
        assert set(payload) == REPORT_KEYS
        assert payload["ok"] is False
        assert payload["findings"] == []
        assert Path(payload["workspace"]).is_absolute()

def test_symlink_loop_stays_a_json_gate_error(tmp_path, capsys):
    """R3 nit: a path that cannot be resolved must still be rc=2 JSON, not a traceback."""
    loop_a = tmp_path / "loop-a"
    loop_b = tmp_path / "loop-b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    assert main([str(loop_a), "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert set(payload) == REPORT_KEYS
# ── module-source rules (mjs-source / js-source, 2026-12-16 ruling) ──

def make_module_repo(workspace: Path, name: str, files: dict) -> Path:
    """A git checkout holding *files*, staged so ``git ls-files`` sees them."""
    repo = workspace / name

    for relative, content in files.items():
        target = repo / relative
        target.parent.mkdir(parents = True, exist_ok = True)
        target.write_text(content, encoding = "utf-8")

    repo.mkdir(parents = True, exist_ok = True)
    subprocess.run(["git", "init", "-q"], cwd = repo, check = True)
    subprocess.run(["git", "add", "-A"], cwd = repo, check = True)
    return repo

def baseline_body(*lines: str) -> str:
    """A ledger body whose only table is ``[module_baseline]``."""
    return "\n".join(("[module_baseline]", *lines))

def test_new_mjs_outside_the_baseline_is_a_violation(tmp_path, capsys):
    workspace = workspace_with(tmp_path, baseline_body('"app/src/old.mjs" = { classification = "source-pending", reason = "migration" }'))
    make_module_repo(workspace, "app", {"src/old.mjs": "export {}\n", "src/new.mjs": "export {}\n"})
    assert main([str(workspace)]) == 1
    captured = capsys.readouterr()
    assert "app/src/new.mjs: mjs-source" in captured.err
    assert "app/src/old.mjs: mjs-source" not in captured.err
    assert "baseline: 1 entry(ies) still registered" in captured.err

def test_cjs_is_judged_by_mjs_source(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n", "tools/legacy.cjs": "module.exports = {}\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert {"path": "app/tools/legacy.cjs", "repo": "app", "kind": ".cjs", "rule": "mjs-source"} in payload["findings"]

def test_jsx_is_banned_outright(tmp_path, capsys):
    """(2026-12-22 ruling): a tracked .jsx is ALWAYS a violation — JSX source
    files are banned outright and family frontends are TypeScript only
    (MUT:jsx-banned)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n", "src/widget.jsx": "export default () => null;\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert {"path": "app/src/widget.jsx", "repo": "app", "kind": ".jsx", "rule": "mjs-source"} in payload["findings"]

def test_jsx_artifact_entry_is_a_ledger_error(tmp_path, capsys):
    """The artifact tag is not a way out for .jsx either (MUT:jsx-artifact-refused)."""
    body = baseline_body('"app/src/widget.jsx" = { classification = "artifact", reason = "generated" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "app", {"src/widget.jsx": "export default () => null;\n"})
    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "never a build output" in captured.err

def test_unregistered_js_is_a_violation(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n", "src/helper.js": "export {}\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert {"path": "app/src/helper.js", "repo": "app", "kind": ".js", "rule": "js-source"} in payload["findings"]

def test_js_artifact_entry_satisfies_the_rule(tmp_path):
    body = baseline_body('"app/src/bundle.js" = { classification = "artifact", reason = "generated bundle + drift test" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "app", {"src/bundle.js": "export {}\n"})
    assert main([str(workspace)]) == 0

def test_mjs_artifact_entry_is_a_ledger_error(tmp_path, capsys):
    """The artifact tag is not a way out for .mjs: the ruling bans them outright (MUT:mjs-artifact-refused)."""
    body = baseline_body('"app/src/mod.mjs" = { classification = "artifact", reason = "generated" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "app", {"src/mod.mjs": "export {}\n"})
    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "never a build output" in captured.err

def test_baseline_keys_are_exact_paths_not_globs(tmp_path, capsys):
    """NEGATIVE CONTROL: a glob entry must not silence the next new .mjs (MUT:baseline-exact-path).

    A fnmatch-based baseline would absorb ``src/next.mjs`` under the glob and
    the ban would be gone for that directory forever — which is the whole
    failure mode the ruling exists to stop. The glob is also reported stale,
    so an author who writes one sees it on the very next run (MUT:baseline-exact-path).
    """
    workspace = workspace_with(tmp_path, baseline_body('"app/src/*.mjs" = { classification = "source-pending", reason = "bogus glob" }'))
    make_module_repo(workspace, "app", {"src/next.mjs": "export {}\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert [item["path"] for item in payload["findings"]] == ["app/src/next.mjs"]
    assert [entry["path"] for entry in payload["baseline_stale"]] == ["app/src/*.mjs"]

def test_bogus_baseline_path_silences_nothing(tmp_path, capsys):
    """NEGATIVE CONTROL: registering a path that is not the offending file (MUT:baseline-stale-report).

    The unrelated file must still red, and the entry must be reported stale —
    otherwise a typo in the ledger would read as a green gate (MUT:baseline-stale-report).
    """
    workspace = workspace_with(tmp_path, baseline_body('"app/src/typo.mjs" = { classification = "source-pending", reason = "typo" }'))
    make_module_repo(workspace, "app", {"src/real.mjs": "export {}\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert [item["path"] for item in payload["findings"]] == ["app/src/real.mjs"]
    assert [entry["path"] for entry in payload["baseline_stale"]] == ["app/src/typo.mjs"]

def test_build_output_directories_are_pruned(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n", "dist/app.js": "export {}\n", "packages/web/node_modules/dep/index.js": "export {}\n", "crates/ui/target/debug/a.js": "x\n", "packages/x/generated/b.js": "x\n"})
    assert main([str(workspace), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == []
    assert payload["skipped"] == 4
    assert payload["module_files"] == 0

def test_distro_is_not_pruned_by_the_dist_substring(tmp_path, capsys):
    """The ignore set matches path COMPONENTS: ``distro/`` is a real source dir (MUT:prune-component)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n", "distro/app.js": "export {}\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert [item["path"] for item in payload["findings"]] == ["app/distro/app.js"]

def test_untracked_module_file_is_ignored(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    repo = make_module_repo(workspace, "app", {"a.sh": "x\n"})
    (repo / "untracked.mjs").write_text("export {}\n", encoding = "utf-8")
    assert main([str(workspace)]) == 0

def test_exempt_repos_does_not_cover_module_files(tmp_path, capsys):
    """A frozen repository keeps its shell scripts, never its .mjs/.cjs (MUT:exempt-repos-modules).

    A blanket per-repository exemption would hide module files from the one
    list the ruling says must shrink to empty, so the baseline stays the only
    escape for them. The shell script beside them is still covered (MUT:exempt-repos-modules).
    """
    workspace = workspace_with(tmp_path, '[exempt_repos]\nkei = "frozen repository"\n')
    make_module_repo(workspace, "kei", {"tools/a.mjs": "export {}\n", "tools/b.js": "export {}\n", "tools/legacy.sh": "x\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert sorted(item["path"] for item in payload["findings"]) == ["kei/tools/a.mjs", "kei/tools/b.js"]
    assert payload["exempted"] == 1

def test_source_pending_counts_are_reported_per_repo(tmp_path, capsys):
    body = baseline_body('"one/src/a.mjs" = { classification = "source-pending", reason = "delay" }', '"two/src/b.mjs" = { classification = "source-pending", reason = "delay" }', '"two/src/c.js" = { classification = "artifact", reason = "generated" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "one", {"src/a.mjs": "export {}\n"})
    make_module_repo(workspace, "two", {"src/b.mjs": "export {}\n", "src/c.js": "export {}\n"})
    assert main([str(workspace), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["source_pending_by_repo"] == {"one": 1, "two": 1}
    assert payload["baselined"] == 3

def test_baseline_remainder_is_printed_every_run(tmp_path, capsys):
    """The baseline is temporary, so a green run still names what is left (MUT:baseline-remainder)."""
    body = baseline_body('"app/src/legacy.mjs" = { classification = "source-pending", reason = "wave 2" }', '"app/src/bundle.js" = { classification = "artifact", reason = "generated" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "app", {"src/legacy.mjs": "export {}\n", "src/bundle.js": "export {}\n"})
    assert main([str(workspace)]) == 0
    captured = capsys.readouterr()
    assert "baseline: 2 entry(ies) still registered" in captured.err
    assert "mjs-source 1" in captured.err
    assert "js-source 1 — 0 source-pending, 1 artifact" in captured.err
    assert "source-pending by repository: app 1" in captured.err

def test_empty_baseline_says_so(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n"})
    assert main([str(workspace)]) == 0
    assert "baseline: empty" in capsys.readouterr().err

def test_baseline_entry_needs_a_classification(tmp_path, capsys):
    workspace = workspace_with(tmp_path, baseline_body('"app/src/a.js" = { reason = "no classification" }'))
    make_module_repo(workspace, "app", {"src/a.js": "export {}\n"})
    assert main([str(workspace)]) == 2
    assert "needs classification" in capsys.readouterr().err

def test_baseline_entry_needs_a_reason(tmp_path, capsys):
    workspace = workspace_with(tmp_path, baseline_body('"app/src/a.js" = { classification = "source-pending", reason = "  " }'))
    make_module_repo(workspace, "app", {"src/a.js": "export {}\n"})
    assert main([str(workspace)]) == 2
    assert "has no reason" in capsys.readouterr().err

def test_baseline_entry_rejects_unknown_keys(tmp_path, capsys):
    workspace = workspace_with(tmp_path, baseline_body('"app/src/a.js" = { classification = "source-pending", reason = "x", owner = "y" }'))
    make_module_repo(workspace, "app", {"src/a.js": "export {}\n"})
    assert main([str(workspace)]) == 2
    assert "unknown key(s)" in capsys.readouterr().err

def test_baseline_key_must_name_a_module_file(tmp_path, capsys):
    workspace = workspace_with(tmp_path, baseline_body('"app/src/a.ts" = { classification = "source-pending", reason = "x" }'))
    make_module_repo(workspace, "app", {"src/a.ts": "export {}\n"})
    assert main([str(workspace)]) == 2
    assert "does not name a .mjs/.cjs/.jsx/.js file" in capsys.readouterr().err

def test_exempt_table_refuses_module_files(tmp_path, capsys):
    """One table per policy: a .mjs cannot be parked in the script allowlist (MUT:exempt-table-module)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/src/a.mjs" = "looks like a script exemption"\n')
    make_module_repo(workspace, "app", {"src/a.mjs": "export {}\n"})
    assert main([str(workspace)]) == 2
    assert ".mjs/.cjs/.jsx/.js files are registered in [module_baseline]" in capsys.readouterr().err

def test_workspace_tools_module_files_are_scanned(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n"})
    tools = workspace / "_tools"
    tools.mkdir()
    (tools / "rogue.mjs").write_text("export {}\n", encoding = "utf-8")
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert {"path": "_tools/rogue.mjs", "repo": "_tools", "kind": ".mjs", "rule": "mjs-source"} in payload["findings"]

def test_mjs_under_a_build_output_directory_is_still_a_violation(tmp_path, capsys):
    """A .mjs/.cjs is never build output, so dist/ must not prune it (MUT:mjs-never-pruned)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n", "dist/banned.mjs": "export {}\n", "dist/app.js": "export {}\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == [{"path": "app/dist/banned.mjs", "repo": "app", "kind": ".mjs", "rule": "mjs-source"}]
    assert payload["skipped"] == 1
    assert payload["module_files"] == 1

def test_uppercase_suffixes_are_judged_by_the_same_rules(tmp_path, capsys):
    """The rule is about the file kind: .JS / .MJS are judged like .js / .mjs (MUT:case-insensitive-suffix)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n", "src/Tool.JS": "export {}\n", "src/Mod.MJS": "export {}\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    by_path = {item["path"]: item["rule"] for item in payload["findings"]}
    assert by_path == {"app/src/Tool.JS": "js-source", "app/src/Mod.MJS": "mjs-source"}

def test_baseline_entry_under_a_pruned_directory_is_redundant_not_stale(tmp_path, capsys):
    """The pruned .js EXISTS: the ledger entry is redundant, not a stale path (MUT:pruned-baseline)."""
    workspace = workspace_with(tmp_path, baseline_body('"app/dist/app.js" = { classification = "artifact", reason = "pruned" }'))
    make_module_repo(workspace, "app", {"dist/app.js": "export {}\n"})
    assert main([str(workspace), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == []
    assert payload["skipped"] == 1
    assert payload["baseline_stale"] == []
    assert [entry["path"] for entry in payload["baseline_pruned"]] == ["app/dist/app.js"]

def test_baselined_entry_stays_live_in_the_remainder_audit(tmp_path, capsys):
    """A live baselined file matches its entry: 0 stale, 1 baselined, no stale line (MUT:baselined-not-stale)."""
    body = baseline_body('"app/src/live.mjs" = { classification = "source-pending", reason = "wave 2" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "app", {"src/live.mjs": "export {}\n"})
    assert main([str(workspace)]) == 0
    captured = capsys.readouterr()
    assert "baseline: 1 entry(ies) still registered" in captured.err
    assert "stale:" not in captured.err
    assert "1 baselined" in captured.err

def test_baseline_pruned_is_reported_in_the_text_output(tmp_path, capsys):
    """The pruned entry gets its own line, not the stale one (MUT:pruned-baseline)."""
    workspace = workspace_with(tmp_path, baseline_body('"app/dist/app.js" = { classification = "artifact", reason = "pruned" }'))
    make_module_repo(workspace, "app", {"dist/app.js": "export {}\n"})
    assert main([str(workspace)]) == 0
    captured = capsys.readouterr()
    assert "pruned: 1 entry(ies)" in captured.err
    assert "stale:" not in captured.err

def test_stale_baseline_is_rendered_in_the_text_output(tmp_path, capsys):
    """A baseline key with no tracked file renders its own stale line (MUT:stale-text)."""
    body = baseline_body('"app/src/bundle.js" = { classification = "artifact", reason = "generated" }', '"app/src/gone.mjs" = { classification = "source-pending", reason = "typo" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "app", {"src/bundle.js": "export {}\n"})
    assert main([str(workspace)]) == 0
    captured = capsys.readouterr()
    assert "stale: 1 entry(ies) match no tracked file (delete them): app/src/gone.mjs" in captured.err

def test_all_clear_line_is_rendered_for_an_mjs_free_baseline(tmp_path, capsys):
    """With no .mjs/.cjs entry left, the remainder prints the all-clear line (MUT:all-clear-line)."""
    workspace = workspace_with(tmp_path, baseline_body('"app/src/bundle.js" = { classification = "artifact", reason = "generated" }'))
    make_module_repo(workspace, "app", {"src/bundle.js": "export {}\n"})
    assert main([str(workspace)]) == 0
    captured = capsys.readouterr()
    assert "mjs-source 0 — no .mjs/.cjs/.jsx entry remains: the ban is fully enforced" in captured.err

def test_all_clear_line_is_absent_while_banned_entries_remain(tmp_path, capsys):
    """A non-empty .mjs baseline prints the list, never the all-clear line (MUT:all-clear-absence)."""
    workspace = workspace_with(tmp_path, baseline_body('"app/src/legacy.mjs" = { classification = "source-pending", reason = "wave 2" }'))
    make_module_repo(workspace, "app", {"src/legacy.mjs": "export {}\n"})
    assert main([str(workspace)]) == 0
    captured = capsys.readouterr()
    assert "mjs-source 1 — migrate each" in captured.err
    assert "mjs-source 0" not in captured.err
    assert "ban is fully enforced" not in captured.err

def test_all_clear_line_is_absent_while_mjs_findings_exist(tmp_path, capsys):
    """An unregistered .mjs finding suppresses the all-clear line (MUT:all-clear-findings)."""
    workspace = workspace_with(tmp_path, baseline_body('"app/src/bundle.js" = { classification = "artifact", reason = "generated" }'))
    make_module_repo(workspace, "app", {"src/bundle.js": "export {}\n", "src/new.mjs": "export {}\n"})
    assert main([str(workspace)]) == 1
    captured = capsys.readouterr()
    assert "src/new.mjs: mjs-source" in captured.err
    assert "mjs-source 0" not in captured.err
    assert "ban is fully enforced" not in captured.err

def test_hooks_module_files_are_scanned(tmp_path, capsys):
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n"})
    hooks = workspace / "_hooks"
    hooks.mkdir()
    (hooks / "rogue.mjs").write_text("export {}\n", encoding = "utf-8")
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert {"path": "_hooks/rogue.mjs", "repo": "_hooks", "kind": ".mjs", "rule": "mjs-source"} in payload["findings"]

def test_workspace_tools_walk_prunes_never_source_directories(tmp_path, capsys):
    """A .sh under _tools/node_modules is out of scope; a .mjs beside it is not (MUT:tools-walk-prune)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n"})
    dep = workspace / "_tools" / "node_modules" / "dep"
    dep.mkdir(parents = True)
    (dep / "helper.sh").write_text("#!/bin/sh\nx\n", encoding = "utf-8")
    (dep / "helper.js").write_text("export {}\n", encoding = "utf-8")
    (dep / "helper.mjs").write_text("export {}\n", encoding = "utf-8")
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == [{"path": "_tools/node_modules/dep/helper.mjs", "repo": "_tools", "kind": ".mjs", "rule": "mjs-source"}]
    assert payload["skipped"] == 1

def test_uppercase_mjs_artifact_entry_is_a_ledger_error(tmp_path, capsys):
    """An uppercase .MJS baselined as artifact is the same ledger error (MUT:mjs-artifact-case)."""
    body = baseline_body('"app/src/B.MJS" = { classification = "artifact", reason = "generated" }')
    workspace = workspace_with(tmp_path, body)
    make_module_repo(workspace, "app", {"src/B.MJS": "export {}\n"})
    assert main([str(workspace)]) == 2
    captured = capsys.readouterr()
    assert "never a build output" in captured.err

def test_workspace_tools_walk_judges_uppercase_suffixes(tmp_path, capsys):
    """Uppercase suffixes under _tools/ are walked and routed by kind (MUT:tools-walk-case)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n"})
    tools = workspace / "_tools"
    tools.mkdir()
    (tools / "Rogue.MJS").write_text("export {}\n", encoding = "utf-8")
    (tools / "Rogue.SH").write_text("#!/bin/sh\n", encoding = "utf-8")
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert sorted((item["path"], item["rule"]) for item in payload["findings"]) == [("_tools/Rogue.MJS", "mjs-source"), ("_tools/Rogue.SH", "script-source")]

def test_exempt_table_refuses_uppercase_module_files(tmp_path, capsys):
    """An uppercase .MJS or .JS in [exempt] is the same ledger error (MUT:exempt-table-case)."""

    for index, spelling in enumerate(("app/src/B.MJS", "app/src/C.JS")):
        workspace = tmp_path / ("case%d" % index)
        workspace.mkdir()
        workspace_with(workspace, '[exempt]\n"%s" = "looks like a script exemption"\n' % spelling)
        make_module_repo(workspace, "app", {"src/" + spelling.rsplit("/", 1)[1]: "export {}\n"})
        assert main([str(workspace)]) == 2
        assert ".mjs/.cjs/.jsx/.js files are registered in [module_baseline]" in capsys.readouterr().err

class test_the_help_description_names_every_module_suffix:
    """The argparse description is the user-visible statement of the ban;
    a suffix added to the constants must appear here too (mut round 1, F5:
    reverting .jsx in the description left every test green)."""

    @staticmethod
    def _main_source() -> str:
        return inspect.getsource(tool_audit.main)

    def test_the_description_names_every_module_suffix(self):
        assert ".mjs/.cjs/.jsx/.js" in self._main_source()

def test_selftest_banner_enumerates_the_controls_that_ran(capsys):
    """The banner is derived from the control lists, not hand-written (MUT:selftest-banner)."""
    assert selftest() == 0
    banner = capsys.readouterr().out.strip()
    assert banner == "selftest OK: 6 positive control(s) [mjs-source red, js-source red, script-source red, .mjs under dist/ red, distro/ judged, unregistered .sh rc red]; 11 negative control(s) [baseline paths green, registered .sh green, .sh.retired-* out of scope, [exempt] glob registers, build-output .js pruned, _tools never-source script pruned, glob entry silences nothing, bogus path silences nothing, pruned baseline is redundant, not stale, exempt_repos does not cover modules, registered .sh rc green]; 8 ledger refusal(s) [artifact-tagged .mjs, unknown classification, blank reason, bare-string entry, non-module key, unexpected entry key, [exempt] naming a module file, blank ledger]"

def test_tracked_script_under_a_never_source_dir_is_pruned(tmp_path, capsys):
    """The never-source set prunes a tracked .sh in a checkout too (MUT:script-prune-boundary)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/tools/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"tools/a.sh": "x\n", "dist/build.sh": "x\n"})
    assert main([str(workspace), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == []
    assert payload["script_files"] == 1

def test_uppercase_script_suffix_is_audited_and_exempt_glob_stays_case_sensitive(tmp_path, capsys):
    """Suffix selection is case-insensitive; [exempt] globs remain fnmatchcase (MUT:script-suffix-case)."""
    workspace = tmp_path / "case"
    workspace.mkdir()
    workspace_with(workspace, '[exempt]\n"app/tools/legacy.SH" = "installer"\n"*.ps1" = "Windows-only"\n')
    make_module_repo(workspace, "app", {"tools/legacy.SH": "x\n", "tools/other.SH": "x\n", "tools/Install.PS1": "Write-Host hi\n"})
    assert main([str(workspace), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert sorted(item["path"] for item in payload["findings"]) == ["app/tools/Install.PS1", "app/tools/other.SH"]

def test_dangling_symlink_under_tools_is_not_a_script(tmp_path, capsys):
    """A dangling symlink under _tools/ is not a regular file and is skipped (MUT:dangling-symlink)."""
    workspace = workspace_with(tmp_path, '[exempt]\n"app/a.sh" = "installer"\n')
    make_module_repo(workspace, "app", {"a.sh": "x\n"})
    tools = workspace / "_tools"
    tools.mkdir()
    (tools / "broken.sh").symlink_to(tools / "missing.sh")
    assert main([str(workspace), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == []

def test_ledger_without_a_fenced_block_is_a_gate_error(tmp_path, capsys):
    workspace = tmp_path
    ledger = workspace / "_ledger" / "tool-exemptions.md"
    ledger.parent.mkdir(parents = True)
    ledger.write_text("# no fence here\n\n" + BEGIN + "\n" + END + "\n", encoding = "utf-8")
    make_repo(workspace, "app", {"a.sh": "x\n"})
    assert main([str(workspace)]) == 2
    assert "no fenced TOML block" in capsys.readouterr().err

def test_ledger_with_an_unclosed_fence_is_a_gate_error(tmp_path, capsys):
    workspace = tmp_path
    ledger = workspace / "_ledger" / "tool-exemptions.md"
    ledger.parent.mkdir(parents = True)
    ledger.write_text(BEGIN + "\n\n```toml\n[exempt]\n" + END + "\n", encoding = "utf-8")
    make_repo(workspace, "app", {"a.sh": "x\n"})
    assert main([str(workspace)]) == 2
    assert "fence is not closed" in capsys.readouterr().err

def test_selftest_passes():
    """The scanner's own controls: known positives, negative controls, refusals (MUT:script-source-selftest)."""
    assert selftest() == 0
