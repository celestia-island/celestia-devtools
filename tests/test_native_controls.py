#!/usr/bin/env python3
# AI-generated with DeepSeek Harness (deepseek-flash); human review pending.
"""Tests for the native-controls gate (celestia_devtools.lint.native_controls).

The built-in selftest covers the scanner's positive and negative corpus. These
tests pin the CLI contract the selftest cannot own: baseline growth/shrink and
invalid baseline handling, JSON and text output, exit codes, inventory counts,
workspace discovery, filtering, and the hikari allowlist.
"""

import json
from celestia_devtools.lint import native_controls as gate

def write_file(root, relative, text):
    """Write a fixture file and return its path."""

    path = root / relative
    path.parent.mkdir(parents = True, exist_ok = True)
    path.write_text(text, encoding = "utf-8")
    return path

def scan(root, repo = "app"):
    """Run the scanner directly and return all four result values."""

    return gate._scan_tree(root, repo)

def run_json(capsys, argv):
    """Run main with JSON output and return (rc, parsed document, stderr)."""

    rc = gate.main(argv)
    captured = capsys.readouterr()
    return rc, json.loads(captured.out), captured.err

class test_selftest:
    """The shipped control corpus must stay green."""

    def test_selftest_passes(self, capsys):
        rc = gate.main(["--selftest"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "passed" in out

class test_scanner:
    """Markup, calls, comments, and the exclusion shapes."""

    def test_tsx_reports_static_types_and_skips_invalid_or_dynamic_inputs(self, tmp_path):
        root = tmp_path / "app"
        write_file(root, "src/View.tsx", """const note = 1;
export function View() {
  return <div><HkInput type="date" /><HInput type={'time'} /><input type="datetime-local" /><input type="text" /><input type={kind} /><Input type="date" /><input type="date" {...props} /><input {...props} type="date" /></div>;
}
// h("input", { type: "date" })
const node = h("input", { type: "month" });
""")
        scanned, findings, inventory, errors = scan(root)
        summary = {(item["rule"], item["type"], item["syntax"], item["tag"]) for item in findings}
        assert scanned == 1
        assert errors == []
        assert summary == {(gate.RULE_WRAPPED_DATETIME, "date", "jsx", "HkInput"), (gate.RULE_WRAPPED_DATETIME, "time", "jsx", "HInput"), (gate.RULE_NATIVE_DATETIME, "datetime-local", "jsx", "input"), (gate.RULE_NATIVE_DATETIME, "date", "jsx", "input"), (gate.RULE_NATIVE_DATETIME, "month", "call", "input")}
        assert all(item["file"] == "src/View.tsx" for item in findings)
        assert all((item["line"] > 0) and (item["column"] > 0) for item in findings)
        assert inventory["native"]["input"].get("datetime-local") == 1
        assert inventory["wrappers"]["HkInput"].get("date") == 1
        assert inventory["wrappers"]["HInput"].get("time") == 1

    def test_vue_template_and_script_are_both_scanned(self, tmp_path):
        root = tmp_path / "app"
        write_file(root, "src/App.vue", """<template>
  <input :type="'date'" />
  <HkInput v-bind:type="'time'" />
  <input :type="kind" />
  <select></select>
  <textarea></textarea>
  <button>x</button>
  <!-- <input type="date" /> -->
</template>
<script setup lang="ts">
// h('input', { type: 'date' });
const note = 'h("input", {type: "date"})';
h('input', {type: 'week'});
</script>
""")
        scanned, findings, inventory, errors = scan(root)
        summary = {(item["rule"], item["type"], item["syntax"], item["tag"]) for item in findings}
        assert scanned == 1
        assert errors == []
        assert summary == {(gate.RULE_NATIVE_DATETIME, "date", "vue", "input"), (gate.RULE_WRAPPED_DATETIME, "time", "vue", "HkInput"), (gate.RULE_NATIVE_DATETIME, "week", "call", "input")}
        assert inventory["native"]["input"].get("week") == 1
        assert inventory["native"]["input"].get("date") == 1
        assert inventory["wrappers"]["HkInput"].get("time") == 1
        assert inventory["native"]["select"] == 1
        assert inventory["native"]["textarea"] == 1
        assert inventory["native"]["button"] == 1

    def test_html_ignores_scripts_and_comments(self, tmp_path):
        root = tmp_path / "app"
        write_file(root, "public/legacy.html", """<input type="month"><input type="text">
<script>const html = '<input type="date">';</script>
<!-- <input type="date"> -->
<HkInput type="week"></HkInput>
""")
        scanned, findings, inventory, errors = scan(root)
        summary = {(item["rule"], item["type"], item["syntax"], item["tag"]) for item in findings}
        assert scanned == 1
        assert errors == []
        assert summary == {(gate.RULE_NATIVE_DATETIME, "month", "html", "input"), (gate.RULE_WRAPPED_DATETIME, "week", "html", "HkInput")}
        assert inventory["native"]["input"].get("text") == 1
        assert inventory["wrappers"]["HkInput"].get("week") == 1

    def test_calls_support_react_and_vue_spellings_and_ignore_comments(self, tmp_path):
        root = tmp_path / "app"
        write_file(root, "src/render.js", """// h('input', {type: 'date'});
/* React.createElement('input', {type: 'time'}); */
React.createElement('input', {type: 'month'});
Vue.h('input', {type: 'week'});
h(HkInput, {type: 'date'});
h('input', {type: kind});
""")
        scanned, findings, inventory, errors = scan(root)
        summary = {(item["rule"], item["type"], item["syntax"], item["tag"]) for item in findings}
        assert scanned == 1
        assert errors == []
        assert summary == {(gate.RULE_NATIVE_DATETIME, "month", "call", "input"), (gate.RULE_NATIVE_DATETIME, "week", "call", "input"), (gate.RULE_WRAPPED_DATETIME, "date", "call", "HkInput")}
        assert inventory["native"]["input"].get("month") == 1

    def test_directory_walk_errors_are_reported(self, tmp_path, monkeypatch):
        def fake_walk(root, onerror = None):
            if onerror is not None:
                onerror(PermissionError("denied subtree"))

            return iter(())

        monkeypatch.setattr(gate.os, "walk", fake_walk)
        scanned, findings, _, errors = scan(tmp_path)
        assert scanned == 0
        assert findings == []
        assert errors == [{"repo": "app", "message": "denied subtree"}]

    def test_whole_file_generated_and_test_filters(self, tmp_path):
        root = tmp_path / "app"
        write_file(root, "src/View.tsx", """<input type="date" />
""")
        write_file(root, "src/View.test.tsx", """<input type="date" />
""")
        write_file(root, "src/View.stories.tsx", """<input type="date" />
""")
        write_file(root, "src/globals.d.ts", """<input type="date" />
""")
        write_file(root, "src/gen.tsx", """// Generated by a tool; do not edit.
<input type="date" />
""")
        write_file(root, "src/min.min.js", """h("input", {type: "date"});
""")
        write_file(root, "dist/out.tsx", """<input type="date" />
""")
        write_file(root, "docs/demo.tsx", """<input type="date" />
""")
        write_file(root, "node_modules/pkg/View.tsx", """<input type="date" />
""")
        scanned, findings, _, errors = scan(root)
        assert scanned == 1
        assert errors == []
        assert len(findings) == 1
        assert findings[0]["file"] == "src/View.tsx"

    def test_hikari_picker_modules_are_exempt_but_other_components_are_not(self, tmp_path):
        root = tmp_path / "hikari"
        write_file(root, "packages/vue/src/components/HkDatePicker.tsx", """<input type="date" />
""")
        write_file(root, "packages/vue/src/components/HkDateTimePicker.tsx", """<input type="datetime-local" />
""")
        write_file(root, "packages/vue/src/components/HkInput.tsx", """<input type="date" />
""")
        write_file(root, "src/View.tsx", """<HkInput type="time" />
""")
        _, findings, _, errors = scan(root, "hikari")
        assert errors == []
        assert [(item["file"], item["rule"], item["type"]) for item in findings] == [
            ("packages/vue/src/components/HkInput.tsx", gate.RULE_NATIVE_DATETIME, "date"),
            ("src/View.tsx", gate.RULE_WRAPPED_DATETIME, "time"),
        ]

class test_baseline:
    """The baseline is a one-way ratchet, not a renewal mechanism."""

    def _fixture(self, tmp_path):
        root = tmp_path / "app"
        write_file(root, "src/A.tsx", """<input type="date" />
""")
        write_file(root, "src/B.tsx", """<HkInput type="time" />
""")
        write_file(root, "src/C.tsx", """h("input", {type: "month"});
""")
        return root

    def test_initial_update_is_visible_then_allows_current_debt(self, tmp_path, capsys):
        root = self._fixture(tmp_path)
        rc = gate.main([str(root)])
        captured = capsys.readouterr()
        assert rc == 1
        assert "[wrapped-datetime-input]" in captured.out
        rc, payload, _ = run_json(capsys, ["--json", "--update-baseline", str(root)])
        assert rc == 1
        assert payload["updated"] is True
        assert payload["summary"]["new"] == 3
        assert payload["baseline"][0]["present"] is False
        baseline_path = root / gate.BASELINE_NAME
        baseline = json.loads(baseline_path.read_text(encoding = "utf-8"))
        assert set(baseline) == {"version", "rules", "files"}
        assert baseline["version"] == 1
        assert baseline["rules"] == {gate.RULE_NATIVE_DATETIME: 2, gate.RULE_WRAPPED_DATETIME: 1}
        assert baseline["files"]["src/A.tsx"] == {gate.RULE_NATIVE_DATETIME: 1}
        rc, payload, _ = run_json(capsys, ["--json", str(root)])
        assert rc == 0
        assert payload["updated"] is False
        assert payload["summary"] == {"findings": 3, "new": 0, "baseline_allowed": 3, "errors": 0}
        assert payload["baseline"][0]["present"] is True
        assert payload["baseline"][0]["stale"] == 0
        assert all(item["allowed"] for item in payload["findings"])
        rc = gate.main([str(root)])
        captured = capsys.readouterr()
        assert rc == 0
        assert "[baseline]" in captured.out

    def test_growth_fails_and_update_refuses_to_launder_it(self, tmp_path, capsys):
        root = self._fixture(tmp_path)
        gate.main(["--update-baseline", str(root)])
        capsys.readouterr()
        write_file(root, "src/D.tsx", """<input type="datetime-local" />
""")
        rc, payload, _ = run_json(capsys, ["--json", str(root)])
        assert rc == 1
        assert payload["summary"]["new"] == 1
        assert any("src/D.tsx: native-datetime-input grew" in item for item in payload["ratchet"])
        assert any("rule native-datetime-input grew" in item for item in payload["ratchet"])
        baseline_path = root / gate.BASELINE_NAME
        before = baseline_path.read_text(encoding = "utf-8")
        rc, payload, stderr = run_json(capsys, ["--json", "--update-baseline", str(root)])
        assert rc == 1
        assert payload["updated"] is False
        assert baseline_path.read_text(encoding = "utf-8") == before
        assert "refusing" in stderr

    def test_shrink_reports_stale_quota_and_update_rewrites_smaller(self, tmp_path, capsys):
        root = self._fixture(tmp_path)
        gate.main(["--update-baseline", str(root)])
        capsys.readouterr()
        (root / "src/C.tsx").unlink()
        rc, payload, _ = run_json(capsys, ["--json", str(root)])
        assert rc == 0
        assert payload["summary"]["new"] == 0
        assert payload["summary"]["baseline_allowed"] == 2
        assert payload["baseline"][0]["stale"] == 1
        rc, payload, _ = run_json(capsys, ["--json", "--update-baseline", str(root)])
        assert rc == 0
        assert payload["updated"] is True
        baseline = json.loads((root / gate.BASELINE_NAME).read_text(encoding = "utf-8"))
        assert baseline["rules"] == {gate.RULE_NATIVE_DATETIME: 1, gate.RULE_WRAPPED_DATETIME: 1}
        assert "src/C.tsx" not in baseline["files"]

    def test_malformed_baselines_fail_closed(self, tmp_path, capsys):
        root = tmp_path / "app"
        write_file(root, "src/View.tsx", """<input type="date" />
""")
        baseline_path = root / gate.BASELINE_NAME
        bad_cases = [("{not json", "invalid JSON"), (json.dumps({"version": 2, "rules": {gate.RULE_NATIVE_DATETIME: 0, gate.RULE_WRAPPED_DATETIME: 0}, "files": {}}), "version"), (json.dumps({"version": 1, "rules": {gate.RULE_NATIVE_DATETIME: 0, gate.RULE_WRAPPED_DATETIME: 0}, "files": {}, "extra": 1}), "unknown top-level"), (json.dumps({"version": 1, "rules": {gate.RULE_NATIVE_DATETIME: 0, gate.RULE_WRAPPED_DATETIME: 0}, "files": {"src/View.tsx": {gate.RULE_NATIVE_DATETIME: 1}}}), "sum"), (json.dumps({"version": 1, "rules": {"other-rule": 0, gate.RULE_NATIVE_DATETIME: 0, gate.RULE_WRAPPED_DATETIME: 0}, "files": {}}), "unknown rule")]

        for content, marker in bad_cases:
            baseline_path.write_text(content, encoding = "utf-8")
            rc, out = gate.main([str(root)]), capsys.readouterr()
            assert rc == 2
            assert marker in out.err
            assert out.out == ""

    def test_update_requires_one_repo_and_no_inventory(self, tmp_path, capsys):
        root = self._fixture(tmp_path)
        second = tmp_path / "other"
        second.mkdir()
        assert gate.main(["--update-baseline", str(root), str(second)]) == 2
        capsys.readouterr()
        assert gate.main(["--update-baseline", "--inventory", str(root)]) == 2
        capsys.readouterr()

class test_cli_contract:
    """Exit codes, document shape, inventory, and usage errors."""

    def test_json_document_finding_shape_and_inventory(self, tmp_path, capsys):
        root = tmp_path / "app"
        write_file(root, "src/View.tsx", """<input type="date" />
<HkInput type="time" />
<input type="text" />
<h1>title</h1>
""")
        rc, payload, _ = run_json(capsys, ["--json", str(root)])
        assert rc == 1
        assert payload["command"] == "native-controls"
        assert payload["mode"] == "repo"
        assert payload["updated"] is False
        assert payload["summary"] == {"findings": 2, "new": 2, "baseline_allowed": 0, "errors": 0}
        assert payload["repos"] == [{"name": "app", "root": str(root.resolve()), "scanned": 1}]
        assert payload["baseline"] == [{"repo": "app", "path": gate.BASELINE_NAME, "present": False, "stale": 0}]
        assert set(payload["findings"][0]) == {"repo", "file", "line", "column", "rule", "tag", "type", "syntax", "allowed"}
        rc, payload, _ = run_json(capsys, ["--json", "--inventory", str(root)])
        assert rc == 0
        assert payload["findings"]
        assert payload["inventory"][0]["native"]["input"]["date"] == 1
        assert payload["inventory"][0]["native"]["input"]["text"] == 1
        assert payload["inventory"][0]["wrappers"]["HkInput"]["time"] == 1
        rc = gate.main(["--inventory", str(root)])
        capture = capsys.readouterr()
        assert rc == 0
        assert "inventory:" in capture.out

    def test_warn_only_and_allow_empty(self, tmp_path, capsys):
        root = tmp_path / "app"
        write_file(root, "src/View.tsx", """<input type="date" />
""")
        assert gate.main([str(root)]) == 1
        capsys.readouterr()
        assert gate.main(["--warn-only", str(root)]) == 0
        capsys.readouterr()
        empty = tmp_path / "empty"
        empty.mkdir()
        assert gate.main([str(empty)]) == 2
        capsys.readouterr()
        rc, payload, _ = run_json(capsys, ["--json", "--allow-empty", str(empty)])
        assert rc == 0
        assert payload["scanned"] == 0

    def test_missing_targets_and_conflicting_modes(self, tmp_path, capsys):
        root = tmp_path / "app"
        root.mkdir()
        assert gate.main([str(tmp_path / "missing")]) == 2
        capsys.readouterr()
        assert gate.main(["--workspace", str(root), str(root)]) == 2
        capsys.readouterr()
        assert gate.main(["--workspace", str(tmp_path / "missing")]) == 2
        capsys.readouterr()
        no_git = tmp_path / "no-git"
        no_git.mkdir()
        assert gate.main(["--workspace", str(no_git)]) == 2
        capsys.readouterr()

    def test_workspace_discovers_direct_git_checkouts(self, tmp_path, capsys):
        workspace = tmp_path / "ws"

        for name in ("alpha", "beta"):
            (workspace / name / ".git").mkdir(parents = True)

        (workspace / "gamma").mkdir(parents = True)
        write_file(workspace / "alpha", "src/View.tsx", """<input type="date" />
""")
        write_file(workspace / "beta", "src/App.vue", """<template><HkInput type="time" /></template>
""")
        write_file(workspace / "gamma", "src/Ignored.tsx", """<input type="date" />
""")
        rc, payload, _ = run_json(capsys, ["--json", "--workspace", str(workspace)])
        assert rc == 1
        assert [repo["name"] for repo in payload["repos"]] == ["alpha", "beta"]
        assert {item["file"] for item in payload["findings"]} == {"src/View.tsx", "src/App.vue"}
        assert payload["scanned"] == 2

class test_identity:
    """Repository identity drives the hikari allowlist and needs no checkout URL quirks."""

    def test_origin_remote_beats_the_directory_name(self, tmp_path, monkeypatch):
        root = tmp_path / "Hikari-worktree"
        root.mkdir()
        calls = []

        def fake(root_arg, arguments):
            calls.append((root_arg, arguments))

            if arguments == ["remote", "get-url", "origin"]:
                return "git@github.com:celestia-org/Hikari.git"

            return None

        monkeypatch.setattr(gate, "_git_output", fake)
        assert gate._repo_identity(root) == "Hikari"
        assert calls == [(root, ["remote", "get-url", "origin"])]
