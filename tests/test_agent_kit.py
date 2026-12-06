"""Tests for the runtime-neutral agent confidence kit (agent/kit.py)."""

from __future__ import annotations
import json
import subprocess
from pathlib import Path
from celestia_devtools.agent import contracts
from celestia_devtools.agent.kit import collect_facts, main

def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check = True, capture_output = True, text = True)

def _repo(root: Path, name: str = "demo") -> Path:
    repo = root / name
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "agent@example.test")
    _git(repo, "config", "user.name", "agent")
    hooks = repo / ".git" / "hooks-empty"
    hooks.mkdir()
    _git(repo, "config", "core.hooksPath", str(hooks))
    _git(repo, "remote", "add", "origin", "https://example.test/demo.git")
    (repo / "README.md").write_text("# Demo\n\nA demo repository.\n", encoding = "utf-8")
    (repo / "justfile").write_text("gate:\n    echo gate\n", encoding = "utf-8")
    (repo / "Cargo.toml").write_text('[package]\nname = "demo"\nversion = "0.1.0"\n', encoding = "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo

class test_facts:
    def test_brief_reports_repo_verify_and_readme(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        assert main(["brief", "--repo", str(repo), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["name"] == "demo"
        assert data["verify"] == ["just gate"]
        assert data["readme_title"] == "Demo"
        assert data["is_git"] is True

    def test_doctor_blocks_a_non_repository(self, tmp_path: Path, capsys):
        assert main(["doctor", "--repo", str(tmp_path)]) == 1
        assert "BLOCKED" in capsys.readouterr().out

    def test_doctor_reports_main_checkout_as_ready_with_note(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        assert main(["doctor", "--repo", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "READY" in out
        assert "main checkout is read-only" in out
        assert "doctor does not run it" in out

    def test_doctor_strict_fails_on_a_dirty_tree(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        (repo / "dirty.txt").write_text("x\n", encoding = "utf-8")
        assert main(["doctor", "--repo", str(repo), "--strict"]) == 1
        assert "DEGRADED" in capsys.readouterr().out

class test_repo_identity:
    def test_repo_name_comes_from_the_common_git_dir(self, tmp_path: Path):
        repo = _repo(tmp_path)
        linked = tmp_path / "linked"
        _git(repo, "worktree", "add", "-q", "--detach", str(linked), "HEAD")
        facts = collect_facts(linked)
        assert facts["worktree"] is True
        assert facts["repo_name"] == "demo"

class test_packet:
    def test_packet_roundtrip(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        out = tmp_path / "task.yaml"
        assert main(["packet", "--repo", str(repo), "--goal", "Add X", "--scope", "src", "--accept", "builds", "--out", str(out)]) == 0
        text = out.read_text(encoding = "utf-8")
        assert "goal: Add X" in text
        assert "verify:" in text
        assert "just gate" in text
        assert main(["packet", "--check", str(out)]) == 0

    def test_packet_check_rejects_missing_field(self, tmp_path: Path, capsys):
        packet = tmp_path / "bad.yaml"
        packet.write_text("goal: x\nrepo: demo\nscope: [src]\n", encoding = "utf-8")
        assert main(["packet", "--check", str(packet)]) == 1
        assert "missing required field" in capsys.readouterr().err

    def test_packet_schema_has_required_fields(self, capsys):
        assert main(["packet", "--schema"]) == 0
        schema = json.loads(capsys.readouterr().out)
        assert set(schema["required"]) == set(contracts.PACKET_REQUIRED)
        assert schema["properties"]["goal"]["pattern"] == "\\S"

        for field in ("scope", "non_goals", "acceptance", "verify", "ask_if", "context"):
            assert schema["properties"][field]["items"]["pattern"] == "\\S"

    def test_confidence_schema_encodes_the_evidence_rules(self, capsys):
        assert main(["confidence", "--schema"]) == 0
        schema = json.loads(capsys.readouterr().out)
        assert "allOf" in schema
        encoded = json.dumps(schema)
        assert '"const": "high"' in encoded
        assert '"minItems": 1' in encoded
        assert schema["properties"]["verified"]["items"]["pattern"] == "\\S"
        assert schema["properties"]["not_verified"]["items"]["pattern"] == "\\S"
        assert schema["properties"]["assumptions"]["items"]["pattern"] == "\\S"
        assert schema["properties"]["next_check"]["items"]["pattern"] == "\\S"

class test_handoff_and_confidence:
    def test_handoff_contains_git_state_and_confidence(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        (repo / "new.txt").write_text("x\n", encoding = "utf-8")
        out = tmp_path / "handoff.md"
        assert main(["handoff", "--repo", str(repo), "--verified", "just gate", "--not-verified", "cross-repo gate not run", "--confidence", "medium", "--out", str(out)]) == 0
        text = out.read_text(encoding = "utf-8")
        assert "new.txt" in text
        assert "confidence: medium" in text
        assert "just gate" in text
        assert "cross-repo gate not run" in text
        assert "untracked files are listed above" in text
        assert main(["confidence", "--check", str(out)]) == 0

    def test_bare_handoff_is_low_and_honest(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        assert main(["handoff", "--repo", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "confidence: low" in out
        assert "no evidence recorded" in out

    def test_handoff_high_confidence_requires_verified(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        assert main(["handoff", "--repo", str(repo), "--confidence", "high"]) == 1
        assert "high confidence requires" in capsys.readouterr().err

    def test_confidence_low_requires_uncertainty(self, tmp_path: Path, capsys):
        packet = tmp_path / "confidence-low.yaml"
        packet.write_text("confidence: low\nverified: []\nnot_verified: []\nassumptions: []\n", encoding = "utf-8")
        assert main(["confidence", "--check", str(packet)]) == 1
        assert "low confidence must name" in capsys.readouterr().err

    def test_confidence_accepts_low_with_assumption(self, tmp_path: Path, capsys):
        packet = tmp_path / "confidence-low-ok.yaml"
        packet.write_text("confidence: low\nverified: []\nnot_verified: [cross-repo]\nassumptions: [the API is stable]\n", encoding = "utf-8")
        assert main(["confidence", "--check", str(packet)]) == 0

class test_prompt:
    def test_implementer_prompt_includes_packet(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        packet = tmp_path / "task.yaml"
        assert main(["packet", "--repo", str(repo), "--goal", "Add X", "--scope", "src", "--accept", "builds", "--out", str(packet)]) == 0
        capsys.readouterr()
        assert main(["prompt", "--role", "implementer", "--packet", str(packet), "--repo", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "five questions" in out
        assert "Add X" in out
        assert "just gate" in out

    def test_prompt_json_is_runtime_neutral(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        assert main(["prompt", "--role", "reviewer", "--repo", str(repo), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["role"] == "reviewer"
        assert "Do not trust" in data["prompt"]
        assert data["facts"]["name"] == "demo"

class test_fleet:
    def test_fleet_scans_sibling_repos(self, tmp_path: Path, capsys):
        _repo(tmp_path, "alpha")
        _repo(tmp_path, "beta")
        assert main(["fleet", "--root", str(tmp_path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        names = {row["facts"]["name"] for row in data["repos"]}
        assert names == {"alpha", "beta"}
        assert all(row["status"] in ("READY", "DEGRADED", "BLOCKED") for row in data["repos"])

class test_malformed_inputs:
    def test_brief_on_a_non_git_directory_does_not_crash(self, tmp_path: Path, capsys):
        assert main(["brief", "--repo", str(tmp_path)]) == 0
        assert "Not a git checkout" in capsys.readouterr().out

    def test_packet_check_survives_a_boolean_yaml_key(self, tmp_path: Path, capsys):
        packet = tmp_path / "workflow.yaml"
        packet.write_text("on: true\ngoal: x\nrepo: demo\n", encoding = "utf-8")
        assert main(["packet", "--check", str(packet)]) == 1
        assert "unknown field" in capsys.readouterr().err

    def test_detached_head_gets_a_readable_branch(self, tmp_path: Path):
        repo = _repo(tmp_path)
        _git(repo, "checkout", "--detach", "HEAD")
        facts = collect_facts(repo)
        assert facts["branch"].startswith("detached@")

    def test_packet_rejects_non_string_goal(self, tmp_path: Path, capsys):
        packet = tmp_path / "nonstring.yaml"
        packet.write_text("goal: 456\nrepo: demo\nscope: [src]\nacceptance: [a]\nverify: [just gate]\nrollback: discard\n", encoding = "utf-8")
        assert main(["packet", "--check", str(packet)]) == 1
        assert "goal must be a string" in capsys.readouterr().err

    def test_confidence_rejects_scalar_verified(self, tmp_path: Path, capsys):
        block = tmp_path / "scalar.yaml"
        block.write_text("confidence: high\nverified: just gate\nnot_verified: []\nassumptions: []\n", encoding = "utf-8")
        assert main(["confidence", "--check", str(block)]) == 1
        assert "verified must be a list of strings" in capsys.readouterr().err

    def test_large_justfile_keeps_the_tail_recipe(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        justfile = repo / "justfile"
        justfile.write_text("# padding\n" + ("# filler\n" * 3000) + "test:\n    echo test\n", encoding = "utf-8")
        assert justfile.stat().st_size > 20000
        facts = collect_facts(repo)
        assert "test" in facts["recipes"]
        assert facts["verify"] == ["just test"]

    def test_packet_rejects_scalar_scope(self, tmp_path: Path, capsys):
        packet = tmp_path / "scalar.yaml"
        packet.write_text("goal: x\nrepo: demo\nscope: src\nacceptance: [a]\nverify: [just gate]\nrollback: discard\n", encoding = "utf-8")
        assert main(["packet", "--check", str(packet)]) == 1
        assert "scope must be a list" in capsys.readouterr().err

    def test_packet_blank_list_entries_are_rejected(self, tmp_path: Path, capsys):
        packet = tmp_path / "blank.yaml"
        packet.write_text("goal: x\nrepo: demo\nscope: ['src', '  ']\nacceptance: [a]\nverify: [just gate]\nrollback: discard\n", encoding = "utf-8")
        assert main(["packet", "--check", str(packet)]) == 1
        assert "scope entries must not be blank" in capsys.readouterr().err

    def test_confidence_blank_evidence_is_rejected(self, tmp_path: Path, capsys):
        block = tmp_path / "blank-confidence.yaml"
        block.write_text("confidence: high\nverified: ['just gate']\nnot_verified: ['  ']\nassumptions: []\n", encoding = "utf-8")
        assert main(["confidence", "--check", str(block)]) == 1
        assert "not_verified entries must not be blank" in capsys.readouterr().err

    def test_confidence_requires_all_schema_fields(self, tmp_path: Path, capsys):
        block = tmp_path / "partial.yaml"
        block.write_text("confidence: medium\nverified: [just gate]\n", encoding = "utf-8")
        assert main(["confidence", "--check", str(block)]) == 1
        assert "missing required field: not_verified" in capsys.readouterr().err

    def test_tab_indented_justfile_header_is_found(self, tmp_path: Path):
        repo = _repo(tmp_path)
        (repo / "justfile").write_text("\tgate:\n\t\techo gate\n", encoding = "utf-8")
        facts = collect_facts(repo)
        assert "gate" in facts["recipes"]
        assert facts["verify"] == ["just gate"]

    def test_fleet_skips_an_unreadable_sibling(self, tmp_path: Path, capsys):
        _repo(tmp_path, "alpha")
        blocked = tmp_path / "blocked"
        blocked.mkdir()
        (blocked / ".git").mkdir()
        blocked.chmod(0)

        try:
            assert main(["fleet", "--root", str(tmp_path), "--json"]) == 0
            data = json.loads(capsys.readouterr().out)
            assert {row["facts"]["name"] for row in data["repos"]} == {"alpha"}
        finally:
            blocked.chmod(0o755)

    def test_clean_handoff_does_not_claim_untracked_files(self, tmp_path: Path, capsys):
        repo = _repo(tmp_path)
        assert main(["handoff", "--repo", str(repo), "--confidence", "low", "--not-verified", "nothing checked"]) == 0
        out = capsys.readouterr().out
        assert "no changes" in out
        assert "untracked files are listed above" not in out

    def test_confidence_template_passes_its_own_check(self, tmp_path: Path, capsys):
        assert main(["confidence", "--template"]) == 0
        template = tmp_path / "template.yaml"
        template.write_text(capsys.readouterr().out, encoding = "utf-8")
        assert main(["confidence", "--check", str(template)]) == 0

    def test_missing_git_binary_is_blocked_not_a_traceback(self, tmp_path: Path, monkeypatch, capsys):
        repo = _repo(tmp_path)
        monkeypatch.setenv("PATH", "")
        assert main(["doctor", "--repo", str(repo)]) == 1
        out = capsys.readouterr().out
        assert "BLOCKED" in out
        assert "git probe failed" in out

    def test_missing_check_file_says_not_found(self, tmp_path: Path, capsys):
        assert main(["packet", "--check", str(tmp_path / "nope.yaml")]) == 1
        assert "file not found" in capsys.readouterr().err

class test_checkout_validity:
    def test_broken_git_dir_blocks_instead_of_faking_a_checkout(self, tmp_path: Path, capsys):
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / ".git").mkdir()
        assert main(["doctor", "--repo", str(broken)]) == 1
        out = capsys.readouterr().out
        assert "BLOCKED" in out
        assert "git probe failed" in out
        assert main(["brief", "--repo", str(broken)]) == 0
        assert "Not a git checkout" in capsys.readouterr().out
        assert main(["handoff", "--repo", str(broken)]) == 1
        assert "not a git repository" in capsys.readouterr().err

    def test_unborn_repository_blocks_without_a_head(self, tmp_path: Path, capsys):
        repo = tmp_path / "unborn"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "master")
        assert main(["doctor", "--repo", str(repo)]) == 1
        out = capsys.readouterr().out
        assert "BLOCKED" in out
        assert "create an initial commit" in out
        assert main(["handoff", "--repo", str(repo)]) == 1
        assert "no HEAD" in capsys.readouterr().err
