#!/usr/bin/env python3
# AI-generated with DeepSeek Harness (deepseek-v4.1-flash-1017); directed and reviewed by the lead agent — SySL-1.0 §2.3 disclosure.
"""Tests for the stale-snapshot rule (``lint.derived_artifacts``).

The rule (ledger L14500): arona #644 changed two ``packages/webui`` sources and
did not rebuild the committed ``crates/arona-ui-assets/dist`` the engine embeds,
so ``master``'s console kept the old sign-out while every gate stayed green. The
repository already shipped the check as an author-run script; nobody ran it.

These cases pin the two halves that can be wrong independently:

* the MATCHER (``glob_match``) — ``fnmatch`` gets ``*`` and ``**`` backwards for
  git paths in both directions, and a gate that judges the wrong files is worse
  than no gate. MUT:glob-doublestar — treating ``**`` like ``*`` makes the
  nested-source cases green (nothing is ever stale); MUT:glob-single means
  treating ``*`` like ``**`` makes the exclusion cases red;
* the MANIFEST (``parse_manifest``) — every malformed shape is a refusal, never
  a silent "no sources declared". MUT:manifest-validation — dropping the
  unknown-key / required-key checks makes those cases green.
"""

from __future__ import annotations
import json
from pathlib import Path
import pytest
from celestia_devtools.core.cli import COMMANDS
from celestia_devtools.lint import derived_artifacts
from celestia_devtools.lint.derived_artifacts import EXIT_REFUSED, MANIFEST_NAME, check, glob_match, parse_manifest

CONSOLE_MANIFEST = """# Committed build outputs and the sources they are built from.
[[artifact]]
name = "console"
sources = ["packages/webui/**", "packages/ui/**"]
exclude = ["**/*.test.ts", "**/__snapshots__/**"]
output = ["crates/arona-ui-assets/dist/**"]
"""

class test_glob_match:
    """The truth table: one row per semantic decision the matcher makes."""

    # `**` crosses directories; a single `*` stays inside one segment; `**/`
    # also matches at the root; an infix `**` may collapse to nothing; a
    # leading `/` is not special; matching is case-sensitive (git paths are).
    @pytest.mark.parametrize(("pattern", "path", "expected"), [("a/**", "a/b/c", True), ("a/**", "a/b", True), ("a/**", "a", False), ("/a/b", "a/b", True), ("a/b", "/a/b", True), ("a/*", "a/b", True), ("a/*", "a/b/c", False), ("a/**/b", "a/b", True), ("a/**/b", "a/x/y/b", True), ("**/*.test.ts", "useHighlight.test.ts", True), ("**/*.test.ts", "packages/vue/useHighlight.test.ts", True), ("crates/dist/**", "CRATES/dist/index.js", False), ("crates/arona-ui-assets/dist/**", "crates/arona-ui-assets/dist/index.html", True), ("crates/arona-ui-assets/dist/**", "crates/arona-ui-assets/README.md", False)])
    def test_truth_table(self, pattern, path, expected):
        assert glob_match(pattern, path) is expected

    def test_an_exclude_glob_prunes_a_test_file(self):
        """The exclusion is checked on the same path — a `.test.ts` is not a source.

        MUT:glob-exclude — dropping the `exclude` half of ``artifact.judge``
        makes this fail (the test file counts as a source change and the
        snapshot reads stale).
        """
        parsed, problems = parse_manifest(CONSOLE_MANIFEST)
        assert problems == []
        artifact = parsed.artifacts[0]
        changed_sources, changed_output = artifact.judge(["packages/webui/src/App.test.ts", "packages/webui/src/__snapshots__/chrome.snap"])
        assert changed_sources == []
        assert changed_output == []

    def test_an_unclosed_class_is_a_malformed_glob(self):
        assert derived_artifacts.glob_problem("a/[bc") is not None
        assert derived_artifacts.glob_problem("") is not None
        assert derived_artifacts.glob_problem("a/**") is None

def _entry(**overrides) -> str:
    """One manifest built from named values, so each case states only its delta."""
    values = {"name": '"console"', "sources": '["packages/webui/**"]', "output": '["crates/dist/**"]'}
    # `None` means "omit this key" (the missing-key case); any other value is
    # written verbatim, which is how the non-list / empty / nameless cases are
    # spelled.
    values.update(overrides)
    lines = ["[[artifact]]"]

    for key, value in values.items():
        if value is not None:
            lines.append(f"{key} = {value}")

    return "\n".join(lines) + "\n"

class test_manifest_validation:
    @pytest.mark.parametrize("text,needle", [("this is not toml = = =", "is not valid TOML"), ('artefact = []\n' + _entry(), "unknown key(s) ['artefact']"), ("# just a comment\n", "declares no [[artifact]] entry"), ("artifact = []\n", "declares an empty [[artifact]] list"), ('artifact = {name = "x"}\n', "must be an array of tables"), (_entry(name = None), "is missing required key(s) ['name']"), (_entry(name = '""'), "has no usable name"), (_entry(sources = None), "is missing required key(s) ['sources']"), (_entry(sources = "[]"), "sources must be a non-empty array"), (_entry(output = None), "is missing required key(s) ['output']"), (_entry(output = '"crates/dist/**"'), "output must be a non-empty array"), (_entry(sourcse = '["packages/webui/**"]'), "unknown key(s) ['sourcse']"), (_entry(exclude = '["a/[bc"]'), "has an unclosed '[' character class"), (_entry(output = '[""]'), "is empty")])
    def test_each_malformed_shape_is_a_refusal(self, text, needle):
        parsed, problems = parse_manifest(text)
        assert parsed is None
        assert any(needle in problem for problem in problems), problems

    def test_a_name_declared_twice_is_refused(self):
        """Two entries under one name would refuse twice for one artifact.

        The refusal line names the artifact; a second entry with the same name
        makes "suppressed 2 refusal(s)" read as two artifacts when it is one.
        MUT:duplicate-name — dropping the check in `parse_manifest` reds this.
        """
        parsed, problems = parse_manifest(_entry() + "\n" + _entry())
        assert parsed is None
        assert any("is declared twice" in problem for problem in problems), problems

    def test_a_padded_name_collides_with_the_same_name(self):
        """Names are compared AFTER trimming — ` console ` and `console` are one artifact.

        MUT:duplicate-name — comparing the raw strings reds this (and the
        exact-duplicate row above stays green, which is why both exist).
        Both orders: dropping the trim on ONE of the two sites (the add, say)
        lets a padded-first pair through, so each order is its own row here.
        """
        padded = _entry(name = '"  console  "')
        for first, second in ((_entry(), padded), (padded, _entry())):
            parsed, problems = parse_manifest(first + "\n" + second)
            assert parsed is None, problems
            assert any("is declared twice" in problem for problem in problems), problems

    def test_a_bom_is_named_in_the_refusal(self):
        """A byte-order mark makes the manifest invalid TOML; the refusal names it.

        The parser's own message is "Invalid statement (at line 1, column 1)" —
        true, useless, and an afternoon for whoever hits it.
        MUT:bom-hint — dropping the hint leaves only that message.
        """
        parsed, problems = parse_manifest("\ufeff" + CONSOLE_MANIFEST)
        assert parsed is None
        assert any("byte-order mark" in problem for problem in problems), problems

    def test_a_stale_refusal_names_the_manifest_file(self):
        """A stale refusal leads with the manifest's file name, then the artifact.

        The CLI prints the line as it comes; the merge gate strips that lead
        so the refusal reads as one sentence. Dropping it here would leave the
        CLI's reader without the file to open. MUT:stale-label-prefix —
        emitting the refusal without `label` reds this.
        """
        out = check(CONSOLE_MANIFEST, ["packages/webui/src/App.tsx"])
        assert out.ok == EXIT_REFUSED
        assert out.problems and out.problems[0].startswith("derived-artifacts.toml: artifact \"console\" has 1 changed source path(s)"), out.problems

    def test_the_named_entry_is_what_a_refusal_points_at(self):
        """A problem inside an entry names the ARTIFACT, not its ordinal.

        MUT:manifest-validation — reverting the label to `[[artifact]] #1`
        leaves the author counting entries instead of grepping a name.
        """
        _parsed, problems = parse_manifest(_entry(exclude = '["a/[bc"]'))
        assert any('artifact "console"' in problem for problem in problems), problems

    def test_a_valid_manifest_parses(self):
        parsed, problems = parse_manifest(CONSOLE_MANIFEST)
        assert problems == []
        assert parsed is not None
        entry = parsed.artifacts[0]
        assert entry.name == "console"
        assert entry.sources == ("packages/webui/**", "packages/ui/**")
        assert entry.output == ("crates/arona-ui-assets/dist/**",)
        assert entry.exclude == ("**/*.test.ts", "**/__snapshots__/**")

    def test_every_problem_is_reported_at_once(self):
        # Two typos in one manifest: one round of thinking fixes both.
        _parsed, problems = parse_manifest(_entry(sourcse = '["a/**"]', output = None))
        assert len(problems) >= 2

class test_the_rule:
    def _judge(self, paths, manifest = CONSOLE_MANIFEST):
        return check(manifest, paths)

    def test_a_source_only_change_refuses_by_name(self):
        out = self._judge(["packages/webui/src/App.tsx", "packages/ui/src/host/index.ts"])
        assert out.ok == derived_artifacts.EXIT_REFUSED
        assert out.problems == ['derived-artifacts.toml: artifact "console" has 2 changed source path(s) but no change under crates/arona-ui-assets/dist/** — rebuild the committed snapshot in this PR (or declare snapshot-gate-waiver: <reason>)']

    def test_source_and_output_is_clean(self):
        out = self._judge(["packages/webui/src/App.tsx", "crates/arona-ui-assets/dist/index.html"])
        assert out.ok == derived_artifacts.EXIT_OK
        assert out.judged == 1

    def test_output_only_is_clean(self):
        assert self._judge(["crates/arona-ui-assets/dist/assets/index-abc.js"]).ok == derived_artifacts.EXIT_OK

    def test_unrelated_paths_are_clean(self):
        assert self._judge(["README.md", "docs/en/guide.md"]).problems == []

    def test_a_removed_source_counts_as_a_change(self):
        # `/pulls/<n>/files` lists a deleted path the same as any other: the
        # rebuild has to follow it.
        out = self._judge(["packages/webui/src/legacy.ts"])
        assert out.ok == derived_artifacts.EXIT_REFUSED

    def test_two_artifacts_only_the_stale_one_refuses(self):
        manifest = CONSOLE_MANIFEST + """
[[artifact]]
name = "docs-bundle"
sources = ["docs/**"]
output = ["static/docs/**"]
"""
        out = self._judge(["packages/webui/src/App.tsx", "crates/arona-ui-assets/dist/index.html", "docs/en/guide.md"], manifest = manifest)
        assert out.judged == 2
        assert len(out.problems) == 1
        assert 'artifact "docs-bundle"' in out.problems[0]

    def test_no_manifest_is_an_inert_report_not_a_refusal(self):
        out = check(None, ["packages/webui/src/App.tsx"], missing_reason = "no manifest at the base")
        assert out.ok == derived_artifacts.EXIT_OK
        assert out.problems == ["no manifest at the base"]

    def test_an_invalid_manifest_is_a_usage_error(self):
        out = check(_entry(sources = None), ["packages/webui/src/App.tsx"])
        assert out.ok == derived_artifacts.EXIT_USAGE

class test_notes:
    def test_editing_the_manifest_is_noted(self):
        """A manifest PR is judged by the BASE copy, and the note says so.

        MUT:note-manifest-edit — removing the note makes this empty, leaving a
        green line whose rule was read from a different revision.
        """
        assert derived_artifacts.notes(CONSOLE_MANIFEST, [MANIFEST_NAME, "packages/webui/src/App.tsx"]) == [f"this PR changes {MANIFEST_NAME} — the version it merges applies from that merge on, not to itself"]

    def test_an_unrelated_pr_gets_no_note(self):
        assert derived_artifacts.notes(CONSOLE_MANIFEST, ["packages/webui/src/App.tsx"]) == []
        assert derived_artifacts.notes(None, [MANIFEST_NAME]) == []

class test_cli:
    def _manifest(self, tmp_path, text = CONSOLE_MANIFEST) -> Path:
        (tmp_path / MANIFEST_NAME).write_text(text, encoding = "utf-8")
        return tmp_path

    def test_a_stale_tree_exits_1(self, tmp_path, capsys):
        root = self._manifest(tmp_path)
        assert derived_artifacts.main([str(root), "--changed", "packages/webui/src/App.tsx"]) == 1
        err = capsys.readouterr().err
        assert "snapshot-gate:" in err
        assert 'artifact "console" has 1 changed source path(s)' in err

    def test_a_clean_tree_exits_0(self, tmp_path, capsys):
        root = self._manifest(tmp_path)
        changed = tmp_path / "changed.txt"
        changed.write_text("packages/webui/src/App.tsx\ncrates/arona-ui-assets/dist/index.html\n", encoding = "utf-8")
        assert derived_artifacts.main([str(root), "--changed-from", str(changed)]) == 0
        assert "ok: 1 artifact(s) judged" in capsys.readouterr().out

    def test_a_tree_without_a_manifest_is_a_loud_skip(self, tmp_path, capsys):
        assert derived_artifacts.main([str(tmp_path), "--changed", "a.ts"]) == 0
        assert f"no {MANIFEST_NAME} under" in capsys.readouterr().out

    def test_the_json_view_reports_the_same_verdict(self, tmp_path, capsys):
        root = self._manifest(tmp_path)
        assert derived_artifacts.main([str(root), "--changed", "packages/webui/src/App.tsx", "--json"]) == 1
        payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert payload["ok"] == 1
        assert len(payload["problems"]) == 1

    def test_the_command_is_registered(self):
        assert COMMANDS["derived-artifacts"] == "celestia_devtools.lint.derived_artifacts"
