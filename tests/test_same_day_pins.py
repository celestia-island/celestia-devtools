#!/usr/bin/env python3
"""Tests for the same-day release-age pin check (``lint.same_day_pins``).

The rule (ledger L14394): every ``@celestia-island/*`` version a lockfile
resolves that was published inside ``minimumReleaseAge`` must appear verbatim in
``minimumReleaseAgeExclude``, because pnpm's own supply-chain gate refuses the
whole install otherwise and NOTHING on the trunk rolls. On 2026-12-04 chest
shipped three commits onto a lockfile that was already known-red: the check
existed, but only behind a post-merge workflow.

This module is the one implementation — the ``same-day-pins`` command, the
``pr-merge-gate`` lockfile gate and chest's workflow shim all drive it — so its
controls matter twice over. Each negative below is a mutation control:

* `MUT:window-minutes` — the override is dropped and the boundary case reds;
* `MUT:quote-forms` — the exclude regex goes back to a strip-the-trailing-quote
  shape and the quoting case reds;
* `MUT:peer-suffix` — the parenthesis trim goes and the suffix case reds;
* `MUT:missing-pin` — the `pin not in exclude` test is deleted and the
  L14394-shape case goes green;
* `MUT:plain-scalar` — a pin segment may carry spaces again and an unquoted
  `a@1 || 2` entry reads as one string pnpm would refuse;
* `MUT:block-scalar` — a `>-` header is taken as the value and the folded
  selector's pins vanish;
* `MUT:fold-mode` — `>` folds like `|` and the two modes stop disagreeing;
* `MUT:folded-separator` — a line break hands the next line to the pin before
  it, so the shape pnpm rejects reads as two legal pins;
* `MUT:plain-comment` — a plain scalar's trailing `# …` joins the pin;
* `MUT:prunable-fold` — the prunable tail goes back to one line per pin;
* `MUT:scoped-bare-name` — a pin is split with `rpartition("@")` again and two
  scoped BARE names fold into one pseudo-line (0721 PR #83 R2);
* `MUT:registry-failure` — a failed registry query is skipped again and the
  `ok:` line goes green over packages nobody answered for.

The registry is never contacted: ``_fetch_json`` is the module's test seam
(``MUT:fetch-seam`` — the autouse fixture pins it), so a "published just now"
version is a fixture rather than a network fact.
"""

from __future__ import annotations
import json
from pathlib import Path
from urllib.parse import unquote
from datetime import datetime, timedelta, timezone
import pytest
from celestia_devtools.core.cli import COMMANDS
from celestia_devtools.lint import same_day_pins
from celestia_devtools.lint.same_day_pins import _prunable_lines, _selector_pins, check, lock_celestia_versions, lock_celestia_versions_text, packages_section, parse_workspace, prune_candidates

WORKSPACE = """packages:
  - 'packages/webui'
minimumReleaseAge: 1440
minimumReleaseAgeExclude:
  # A comment between the key and the first item is allowed.
  - "@celestia-island/hikari@0.55.532"
  - '@celestia-island/kirino'
  - unquoted-pin@1.0.0
"""

LOCK = """lockfileVersion: '9.0'

importers:

  .:
    dependencies:
      '@celestia-island/kirino':
        specifier: ^0.7
        version: 0.7.5

  packages/webui:
    dependencies:
      '@celestia-island/hikari':
        specifier: ^0.55
        version: 0.55.538

packages:

  '@celestia-island/hikari@0.55.538':
    resolution: {integrity: sha512-x}

  '@celestia-island/hikari@0.55.538(@types/three@0.1.0)':
    resolution: {integrity: sha512-y}

  '@celestia-island/kirino@0.12.0':
    resolution: {integrity: sha512-z}
"""

#: Versions and the publish times the fixtures pretend the registry reports.
OLD = "2026-01-01T00:00:00.000Z"
#: Inside any sane window: the check compares against `now - window`.
FRESH = "2099-01-01T00:00:00.000Z"

def _tree(root: Path, workspace: str = WORKSPACE, lock: str = LOCK) -> Path:
    (root / "pnpm-workspace.yaml").write_text(workspace, encoding = "utf-8")
    (root / "pnpm-lock.yaml").write_text(lock, encoding = "utf-8")
    return root

def _registry(times: dict[str, dict[str, str]]):
    """A ``_fetch_json`` stand-in: package name → its ``time`` table."""
    seen: list[str] = []

    def fetch(url: str) -> dict:
        # The registry URL percent-encodes the scope (`%40celestia-island%2F…`),
        # so the fixture decodes before looking the package up.
        name = unquote(url.rsplit("/", 1)[-1])
        seen.append(name)
        return {"time": times.get(name, {})}

    # `same_day_pins._fetch_json.seen` is the call log; the attribute on THIS
    # object is not what `monkeypatch.setattr` installs, so a test reads it back
    # off the patched module attribute (see test_one_registry_request_per_package).
    fetch.seen = seen  # type: ignore[attr-defined]
    return fetch

@pytest.fixture(autouse = True)
def _offline(monkeypatch):
    """Every test runs against the seam; nothing here touches the network."""
    monkeypatch.setattr(same_day_pins, "_fetch_json", None)

def _combined_selector_workspace() -> str:
    return "minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - '@celestia-island/hikari@0.55.34 || 0.55.53 || 0.55.543'\n  - '@celestia-island/hikari'\n  - \"@celestia-island/kirino@0.7.5\"\n"

class test_parsing:
    def test_every_quoting_form_is_read(self, tmp_path):
        # MUT:quote-forms — the strip-the-trailing-quote shape needs a closing
        # quote that a bare entry does not have, so `'@celestia-island/kirino'`
        # came back with its quotes and was reported prunable on every run.
        window, exclude = parse_workspace(_tree(tmp_path) / "pnpm-workspace.yaml")
        assert window == 1440
        assert exclude == {"@celestia-island/hikari@0.55.532", "@celestia-island/kirino", "unquoted-pin@1.0.0"}

    def test_a_combined_selector_contributes_every_pin(self, tmp_path):
        # MUT:combined-selector — wowsp keeps one exclude line with fifty-six
        # versions joined by `||`, ayane another; read as one string, the
        # freshly appended version came back MISSING PIN and the lockfile gate
        # refused a PR whose pin pnpm itself accepts (wowsp #2166, the gate's
        # first live run). The bare-family-name prefix must carry over to each
        # version-only segment, and a scoped name's own `@` must survive.
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text(_combined_selector_workspace(), encoding = "utf-8")
        window, exclude = parse_workspace(path)
        assert window == 1440
        assert exclude == {"@celestia-island/hikari@0.55.34", "@celestia-island/hikari@0.55.53", "@celestia-island/hikari@0.55.543", "@celestia-island/hikari", "@celestia-island/kirino@0.7.5"}

    def test_a_combined_selector_names_its_own_package_per_segment(self, tmp_path):
        # MUT:mixed-selector — a segment that carries a full `name@version`
        # is taken verbatim; only version-only segments inherit the first
        # segment's package name. A bare-family-name FIRST segment lends
        # nothing (there is no version to inherit from): the inert result is
        # documented on `_selector_pins`, not matched by the gate.
        assert _selector_pins("a@1 || b@2 || 3") == {"a@1", "b@2", "a@3"}
        assert _selector_pins("@celestia-island/hikari@0.55.543") == {"@celestia-island/hikari@0.55.543"}
        assert _selector_pins("@celestia-island/hikari || 0.55.543") == {"@celestia-island/hikari", "@0.55.543"}

    def test_a_workspace_without_a_window_is_an_error(self, tmp_path):
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text("packages:\n  - 'packages/webui'\n", encoding = "utf-8")

        with pytest.raises(ValueError, match = "nothing to check against"):
            parse_workspace(path)

    def test_an_unquoted_combined_entry_is_read_whole(self, tmp_path):
        # MUT:plain-scalar — wowsp's live line (2026-12-05) is exactly this
        # shape, unquoted, and the #353 pin regex (`[^#\s]+`) could not match a
        # value with spaces, so it dropped the WHOLE entry: both brace-expansion
        # pins read absent. A plain scalar runs to a space-separated comment.
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text("minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - undici@7.29.1\n  # the patched pair rides one line\n  - brace-expansion@2.1.7 || 5.0.12  # dev-toolchain\n  - \"@celestia-island/kirino@0.7.5\"  # quoted, so the tail is not a comment\n", encoding = "utf-8")
        window, exclude = parse_workspace(path)
        assert window == 1440
        assert exclude == {"undici@7.29.1", "brace-expansion@2.1.7", "brace-expansion@5.0.12", "@celestia-island/kirino@0.7.5"}

    @pytest.mark.parametrize(("header", "expected"), [(">-", "@celestia-island/ayane@0.3.6 || 0.3.7"), ("|-", "@celestia-island/ayane@0.3.6 ||\n0.3.7")])
    def test_the_fold_mode_decides_the_text_it_hands_over(self, tmp_path, header, expected):
        # MUT:fold-mode — this is what a fold IS, on the one line where the two
        # modes visibly disagree: `>` joins with a space, `|` keeps the break,
        # and `-` drops the trailing newline a kept break would otherwise leave.
        # Both outcomes stay on the legal side here (`||` on either side of the
        # break), so the assertion describes the fold and nothing else; the
        # shapes where it decides legality have their own two tests above.
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text(f"minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - {header}\n    @celestia-island/ayane@0.3.6 ||\n    0.3.7\n  - undici@7.29.1\n", encoding = "utf-8")
        entries = same_day_pins._exclude_entries("  - " + header + "\n    @celestia-island/ayane@0.3.6 ||\n    0.3.7\n")
        assert entries == [expected]
        assert parse_workspace(path)[1] == {"@celestia-island/ayane@0.3.6", "@celestia-island/ayane@0.3.7", "undici@7.29.1"}

    @pytest.mark.parametrize("header", [">-", ">", "|-", "|"])
    def test_a_block_scalar_is_folded_before_it_is_read(self, tmp_path, header):
        # MUT:block-scalar — reading the entry's HEADER gave the pin `'>-'` and
        # ignored the selector pnpm had just accepted, a false MISSING on real
        # data. `>` joins the lines with a space and `|` keeps the break, but
        # WHICH one a file chooses may not change what the selector names: the
        # separator survives the wrap either way (`0.3.6 ||` / `0.3.7`).
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text(f"minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - {header}\n    @celestia-island/ayane@0.3.6 ||\n    0.3.7\n  - undici@7.29.1\n", encoding = "utf-8")
        assert parse_workspace(path)[1] == {"@celestia-island/ayane@0.3.6", "@celestia-island/ayane@0.3.7", "undici@7.29.1"}

    @pytest.mark.parametrize(("header", "expected"), [("|-", {"@celestia-island/ayane@0.3.6"}), ("|", {"@celestia-island/ayane@0.3.6"}), (">-", set()), (">", set())])
    def test_a_break_kept_where_the_separator_lived_names_only_the_first_pin(self, tmp_path, header, expected):
        # The other half of the fold. `|-` keeps the break, so the tail is a
        # bare `0.3.7` that belongs to no package and names no pin; `>-` glues
        # name and tail into `"ayane@0.3.6 0.3.7"`, the exact string pnpm
        # refuses (`Invalid versions union`), and a space inside a pin is not a
        # pin either. Reading the glued form as `ayane@0.3.7` would have been
        # the false PASS: a workspace pnpm rejects, certified green.
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text(f"minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - {header}\n    @celestia-island/ayane@0.3.6\n    0.3.7\n", encoding = "utf-8")
        assert parse_workspace(path)[1] == expected

    @pytest.mark.parametrize("header", ["|-", ">-", "|", ">"])
    def test_a_folded_entry_that_lost_its_separator_names_no_pin(self, tmp_path, header):
        # MUT:folded-separator: the two-way negative control. pnpm REJECTS this
        # shape — `corepack pnpm@11.18.0 install --lockfile-only` answers
        # `[ERR_PNPM_INVALID_MINIMUM_RELEASE_AGE_EXCLUDE] Invalid value in
        # minimumReleaseAgeExclude: Invalid versions union. Found:
        # "ayane@0.3.6 0.3.7". Use exact versions only.` — so gluing the two
        # lines into one selector would turn a false refusal into a false PASS,
        # the one direction the gate must never get wrong. A `|-` block keeps
        # its break (the tail belongs to no package, names no pin); a `>` block
        # does glue them, and the glued string matches no `name@version` the
        # lockfile can carry, so it is inert either way.
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text(f"minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - {header}\n    ayane@0.3.6\n    0.3.7\n", encoding = "utf-8")
        exclude = parse_workspace(path)[1]
        # Whole segments only: no two tokens are ever glued into `ayane@0.3.6 0.3.7`.
        assert not any(" 0.3.7" in pin for pin in exclude)
        assert "ayane@0.3.6 0.3.7" not in exclude

    def test_comments_and_blocks_coexist_in_one_list(self, tmp_path):
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text("minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  # leading comment\n  - \"@celestia-island/hikari@0.55.543\"\n  # between entries\n  - >-\n    # inside the block: not content\n    @celestia-island/ayane@0.3.6 || 0.3.7\n  # after the block\n  - brace-expansion@2.1.7 || 5.0.12\n  - '@celestia-island/kirino'\n", encoding = "utf-8")
        assert parse_workspace(path)[1] == {"@celestia-island/hikari@0.55.543", "@celestia-island/ayane@0.3.6", "@celestia-island/ayane@0.3.7", "brace-expansion@2.1.7", "brace-expansion@5.0.12", "@celestia-island/kirino"}

    def test_a_block_ends_at_the_next_key(self, tmp_path):
        # An exclude list is the LAST key in the family files, but nothing in
        # the format says so: the block's own regex stops at the first column-0
        # line, so a key that follows can never be folded into the last entry.
        path = tmp_path / "pnpm-workspace.yaml"
        path.write_text("minimumReleaseAgeExclude:\n  - >-\n    undici@7.29.1\nminimumReleaseAge: 1440\noverrides:\n  undici: ^7\n", encoding = "utf-8")
        assert parse_workspace(path) == (1440, {"undici@7.29.1"})

    def test_only_the_packages_section_is_read(self, tmp_path):
        # MUT:packages-section — the PRE-FIX shape, a whole-file `'<name>':`
        # scan (no section slice, no indent anchor), reads the importers' BARE
        # names and never checks their real `version:` line, so a same-day
        # kirino pickup would sail through (and each bare name costs a registry
        # request that can never have a publish time). Removing only the
        # section slice keeps the indent anchor and stays green: pnpm 11 writes
        # the package keys at the same 3 spaces an unquoted importers map sits
        # at, so a SECTION-only mutation is not detectable from this fixture.
        pins = lock_celestia_versions(_tree(tmp_path) / "pnpm-lock.yaml")
        assert "@celestia-island/hikari@0.55.538" in pins
        # Indent-anchored at 3: the importers' map is deeper, so it can never
        # be read as a resolution even if the section split were dropped.
        assert not {"hikari", "kirino"} & pins
        # The shipped shape: pnpm writes the packages keys at 3 spaces under a
        # blank line — the read must see those and none of the importers' map.
        # pnpm 11 writes the package keys at the SAME 3 spaces the single-quoted
        # importers map sits at, so the section split is the load-bearing half.
        shipped = lock_celestia_versions_text("lockfileVersion: '9.0'\n\nimporters:\n\n  .:\n    dependencies:\n      '@celestia-island/kirino':\n        specifier: ^0.7\n        version: 0.7.5\n\npackages:\n\n  '@celestia-island/kirino@0.7.5':\n    resolution: {integrity: sha512-z}\n")
        assert shipped == {"@celestia-island/kirino@0.7.5"}, shipped

    def test_a_lockfile_without_a_packages_section_yields_no_pins(self):
        assert packages_section("lockfileVersion: '9.0'\nimporters:\n\n  .:\n    x: 1\n") == ""

    def test_a_peer_suffix_is_stripped(self, tmp_path):
        # MUT:peer-suffix — the exclude list and the registry both speak plain
        # name@version; leaving the suffix makes every peer-resolved package
        # unfindable in the registry and silently skipped.
        pins = lock_celestia_versions(_tree(tmp_path) / "pnpm-lock.yaml")
        assert pins == {"@celestia-island/hikari@0.55.538", "@celestia-island/kirino@0.12.0"}

    def test_prune_candidates_are_pins_no_longer_resolved(self):
        assert prune_candidates({"a@1"}, {"a@1", "b@2"}) == {"b@2"}

class test_check:
    def test_a_pinned_fresh_pickup_passes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": FRESH}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        root = _tree(tmp_path, WORKSPACE.replace('- "@celestia-island/hikari@0.55.532"', '- "@celestia-island/hikari@0.55.538"'))
        code, lines = check(root)
        assert code == 0
        assert "all pinned" in lines[-1]
        assert any("hikari@0.55.538 [PINNED]" in line for line in lines)

    def test_an_unpinned_fresh_pickup_fails_with_the_fix(self, tmp_path, monkeypatch):
        # MUT:missing-pin — this is the L14394 shape: 538 fresh, 532 pinned.
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": FRESH}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        code, lines = check(_tree(tmp_path))
        text = "\n".join(lines)
        assert code == 1
        assert "fresh: @celestia-island/hikari@0.55.538 [MISSING PIN]" in text
        assert '  - "@celestia-island/hikari@0.55.538"' in text

    def test_a_version_past_the_window_is_exempt(self, tmp_path, monkeypatch):
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": OLD}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        code, lines = check(_tree(tmp_path))
        assert code == 0
        assert not any("fresh:" in line for line in lines)

    def test_the_window_boundary(self, tmp_path, monkeypatch):
        # MUT:window-minutes — the override is what makes a boundary testable at
        # all; with it dropped the check reads 1440 from the file and this run
        # reports "past the window" for a version published one minute ago.
        just_inside = (datetime.now(timezone.utc) - timedelta(minutes = 1)).isoformat()
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": just_inside}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        assert check(_tree(tmp_path), window_minutes = 5)[0] == 1
        assert check(_tree(tmp_path), window_minutes = 0)[0] == 0

    def test_prunable_pins_are_reported_but_never_fail(self, tmp_path, monkeypatch):
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": OLD}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        code, lines = check(_tree(tmp_path))
        assert code == 0
        assert any("prunable" in line for line in lines)

    def test_prunable_lines_sort_mixed_segments_without_crashing(self):
        # MUT:mixed-segment-sort — a prerelease tail (`7.29.1-beta.1`) or a
        # quoted selector that survived into a pin puts a non-numeric segment
        # at a position its siblings fill with digits; the old key built
        # `[int, str]` lists and `sorted` raised `TypeError`, turning a
        # refusal (rc 3) into a crash (R3 S2). Revert to the mixed key and
        # this reds with the TypeError.
        assert _prunable_lines({"undici@7.29.1", "undici@beta"}) == ['  - "undici@7.29.1, beta"']
        assert _prunable_lines({"x@7.29.1", "x@7.29.10", "x@7.29.1-beta.1"}) == ['  - "x@7.29.1, 7.29.1-beta.1, 7.29.10"']

    def test_prunable_lines_survive_an_overlong_digit_segment(self):
        # MUT:long-digit-segment — CPython refuses `int()` on a literal of
        # more than 4300 digits, and the sort key converted every digit
        # segment, so one garbled pin raised `ValueError` and turned the
        # report into a traceback (R4 S2). Revert the length guard and reds.
        assert _prunable_lines({"x@" + ("1" * 4301), "x@beta"}) == [f'  - "x@{"1" * 4301}, beta"']

    def test_a_superscript_digit_orders_as_text_not_a_crash(self):
        # MUT:digit-property — `isdigit()` is wider than `int()`: `²`, `①`, `⑴`
        # and 125 more code points carry the digit property but are not
        # decimal digits, so the old predicate admitted them and `int()`
        # raised (R5 S2, the fourth entry into the same crash). Revert to
        # `isdigit()` and reds. A decimal digit in any script still sorts as
        # a number (`int("١٢٣") == 123`), which is why the predicate is
        # `isdecimal()` and not an ASCII pattern.
        assert _prunable_lines({"x@²", "x@7.29.1"}) == ['  - "x@7.29.1, ²"']
        assert _prunable_lines({"x@١٢٣", "x@١٢٤"}) == ['  - "x@١٢٣, ١٢٤"']

    def test_an_at_less_pin_prints_once_as_itself(self):
        # MUT:at-less-doubled — `rpartition("@")` hands an `@`-less pin back
        # whole as the "version", and the printer then prefixed the group
        # name again: `"undici@undici"` (R4 S3). Revert to the doubled form
        # and this reds.
        assert _prunable_lines({"undici", "packages/webui"}) == ['  - "packages/webui"', '  - "undici"']

    def test_scoped_bare_names_do_not_collapse_into_one_pseudo_line(self):
        # MUT:scoped-bare-name — 0721 PR #83 R2. A scoped BARE exclude entry
        # (`@celestia-island/hikari`) has an `@` at position 0, and rpartition
        # reads it as the separator: package `""`, "version"
        # `"celestia-island/hikari"`. Two such names then shared the empty
        # package and folded into ONE line whose text was
        #   - "@celestia-island/hikari, celestia-island/tairitsu-transport"
        # — two naked names a reader would take for prunable bare pins. Revert
        # to the rpartition split and this reds on the exact pseudo-line.
        lines = _prunable_lines({"@celestia-island/hikari", "@celestia-island/tairitsu-transport"})
        assert lines == ['  - "@celestia-island/hikari"', '  - "@celestia-island/tairitsu-transport"']
        assert not any(", celestia-island/" in line for line in lines)

        # A scope pin keeps its scope AND its version: the split is on the
        # VERSION `@`, so `@celestia-island/hikari@0.55.548` is one pin of
        # MUT:name-guard-removed reds the pseudo-line this note replaces;
        # package `@celestia-island/hikari`, never a bare-name group.
        assert _prunable_lines({"@celestia-island/hikari@0.55.548"}) == ['  - "@celestia-island/hikari@0.55.548"']
        # A bare name and a pin of the SAME package print as two lines: the
        # bare name is NOT a version and must stay visible next to the exact
        # pins (MUT:bare-name-folded-into-versions reddens this).
        assert _prunable_lines({"@celestia-island/hikari@0.55.548", "@celestia-island/hikari"}) == [
            '  - "@celestia-island/hikari@0.55.548"',
            '  - "@celestia-island/hikari"',
        ]
        # The `(+N more)` count must exclude the bare name too: with nine
        # exact pins and a bare name, five print and four are counted — the
        # bare name is a separate line, never a version (MUT:bare-name-counted).
        pkg = "@celestia-island/hikari"
        assert _prunable_lines({pkg} | {f"{pkg}@0.0.{i}" for i in range(9)}) == [
            '  - "@celestia-island/hikari@0.0.0, 0.0.1, 0.0.2, 0.0.3, 0.0.4 (+4 more)"',
            '  - "@celestia-island/hikari"',
        ]

    def test_the_0721_shape_reports_the_real_prunable_names(self, tmp_path, monkeypatch):
        # The live 0721 workspace, reshaped onto this fixture's lockfile: two
        # bare family names (inert, hence prunable) plus one exact pin the
        # lockfile still resolves (NOT prunable). The old split printed
        #   - "@celestia-island/hikari, celestia-island/kirino"
        # for the two bare names while the genuine 0.55.538 pin vanished into
        # the same pseudo-line's "version" text.
        workspace = (
            "minimumReleaseAge: 1440\n"
            "minimumReleaseAgeExclude:\n"
            "  - '@celestia-island/hikari'\n"
            "  - '@celestia-island/kirino'\n"
            "  - '@celestia-island/hikari@0.55.538'\n"
        )
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": OLD}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        code, lines = check(_tree(tmp_path, workspace))
        prunable = lines[next(at for at, line in enumerate(lines) if "prunable (window closed" in line):]
        assert code == 0
        # Both bare names are listed, each as its own honest line...
        assert '  - "@celestia-island/hikari"' in prunable
        assert '  - "@celestia-island/kirino"' in prunable
        # ...and no line splices two names together.
        assert not any(", @celestia-island/" in line or ", celestia-island/" in line for line in prunable)
        # The exact pin the lockfile still resolves is NOT prunable.
        assert not any("0.55.538" in line for line in prunable)

    def test_prunable_lines_fold_per_package_and_keep_the_missing_block_on_top(self, tmp_path, monkeypatch):
        # MUT:prunable-fold — one combined hikari selector owns dozens of inert
        # pins, and listing each on its own buried the actionable part of the
        # report under ~60 lines of housekeeping. The report reads head to tail,
        # so the MISSING block is FIRST by construction; this pins that the fold
        # did not move it and that the names survive.
        many = " || ".join(f"0.{minor}.0" for minor in range(12))
        workspace = f'minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - "@celestia-island/hikari@{many}"\n'
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": FRESH}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        code, lines = check(_tree(tmp_path, workspace))
        text = "\n".join(lines)
        assert code == 1
        assert "fresh: @celestia-island/hikari@0.55.538 [MISSING PIN]" in text
        assert next(at for at, line in enumerate(lines) if "[MISSING PIN]" in line) < next(at for at, line in enumerate(lines) if "prunable (window closed" in line)
        # Twelve inert versions, one line: five spelled out, the rest counted.
        assert sorted(line for line in lines if line.startswith('  - "@celestia-island/hikari@0.0.0')) == ['  - "@celestia-island/hikari@0.0.0, 0.1.0, 0.2.0, 0.3.0, 0.4.0 (+7 more)"']
        assert not any(("kirino" in line) and line.startswith('  - "') for line in lines)

    def test_a_folded_entry_satisfies_the_gate(self, tmp_path, monkeypatch):
        # End to end, the shape that red a real PR: pnpm accepts a folded
        # selector, so the scanner must not report its version MISSING.
        workspace = "minimumReleaseAge: 1440\nminimumReleaseAgeExclude:\n  - >-\n    @celestia-island/hikari@0.55.532 || 0.55.538\n"
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": FRESH}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        code, lines = check(_tree(tmp_path, workspace))
        assert code == 0, lines
        assert "fresh: @celestia-island/hikari@0.55.538 [PINNED]" in "\n".join(lines)

    def test_one_registry_request_per_package(self, tmp_path, monkeypatch):
        # Preserved from the chest script: two versions of one package must not
        # cost two requests (the packument carries every publish time).
        atomic = "packages:\n\n" + "  '@celestia-island/hikari@0.55.538':\n    resolution: {integrity: sha512-x}\n\n" + "  '@celestia-island/hikari@0.55.532':\n    resolution: {integrity: sha512-w}\n\n" + "  '@celestia-island/kirino@0.12.0':\n    resolution: {integrity: sha512-z}\n"
        fetch = _registry({"@celestia-island/hikari": {"0.55.538": OLD, "0.55.532": OLD}, "@celestia-island/kirino": {"0.12.0": OLD}})
        monkeypatch.setattr(same_day_pins, "_fetch_json", fetch)
        check(_tree(tmp_path, lock = atomic))
        # Two hikari versions, ONE request: the packument carries every time.
        assert same_day_pins._fetch_json.seen == ["@celestia-island/hikari", "@celestia-island/kirino"]

    def test_a_registry_failure_refuses_and_never_prints_ok(self, tmp_path, monkeypatch):
        # MUT:registry-failure — this was fail-open: WARN, skip, `ok: … all
        # pinned`, exit 0. Once chest #2942 deleted the post-merge workflow the
        # merge gate is the only net, so a run that reached no package answered
        # nothing while certifying everything (lead reproduced it with
        # `--registry http://127.0.0.1:59999`). The WARN stays — it is what
        # makes the failure diagnosable — but the verdict is a refusal.
        def boom(url: str) -> dict:
            raise OSError("registry unreachable")

        monkeypatch.setattr(same_day_pins, "_fetch_json", boom)
        code, lines = check(_tree(tmp_path))
        text = "\n".join(lines)
        assert code != 0
        assert not any(line.startswith("ok:") for line in lines)
        assert "WARN: registry query failed for @celestia-island/hikari" in text
        assert ("FAIL: cannot certify pins" in text) and ("@celestia-island/hikari: registry unreachable" in text)
        assert "cannot certify pins" in text

    def test_one_unreachable_package_refuses_the_whole_run(self, tmp_path, monkeypatch):
        # Partial answers are the dangerous shape: kirino answers and is pinned,
        # hikari does not answer at all — exactly the package a pickup lands on.
        # A run that reported the half it saw would read as a whole check.
        def half(url: str) -> dict:
            if "kirino" in url:
                return {"time": {"0.12.0": OLD}}

            raise OSError("registry unreachable")

        monkeypatch.setattr(same_day_pins, "_fetch_json", half)
        code, lines = check(_tree(tmp_path))
        text = "\n".join(lines)
        assert code == 3
        assert "all pinned" not in text
        assert ("FAIL: cannot certify pins" in text) and ("@celestia-island/hikari: registry unreachable" in text)
        assert "kirino" not in text.split("FAIL: cannot certify pins", 1)[1]

    def test_a_missing_pin_and_a_refusal_report_both(self, tmp_path, monkeypatch):
        # Both at once — hikari answers with a fresh unpinned version, kirino is
        # unreachable. The exit code is 1 because there IS a fix to hand over,
        # and the refusal is printed beside it; `ok:` is the one thing neither
        # branch may print.
        def half(url: str) -> dict:
            if "kirino" in url:
                raise OSError("registry unreachable")

            return {"time": {"0.55.538": FRESH}}

        monkeypatch.setattr(same_day_pins, "_fetch_json", half)
        code, lines = check(_tree(tmp_path))
        text = "\n".join(lines)
        assert code == 1
        assert not any(line.startswith("ok:") for line in lines)
        assert "fresh: @celestia-island/hikari@0.55.538 [MISSING PIN]" in text
        assert ("FAIL: cannot certify pins" in text) and ("@celestia-island/kirino: registry unreachable" in text)

    def test_a_version_with_no_publish_time_refuses(self, tmp_path, monkeypatch):
        # MUT:no-publish-time-skip — a version the lockfile resolves but the
        # registry's `time` map does not carry is one the run cannot judge; it
        # used to WARN and skip, so a registry that answered 200 with an empty
        # `time` still reached `ok:` (R2 S2). Revert to WARN+skip and this reds.
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {}, "@celestia-island/kirino": {"time": {"0.7.5": OLD}}}))
        code, lines = check(_tree(tmp_path))
        text = "\n".join(lines)
        assert code == 3
        assert not any(line.startswith("ok:") for line in lines)
        assert "FAIL: cannot certify pins" in text
        assert "@celestia-island/hikari: no publish time in the registry answer" in text

    def test_a_tree_without_the_lockfile_is_an_error(self, tmp_path):
        (tmp_path / "pnpm-workspace.yaml").write_text(WORKSPACE, encoding = "utf-8")
        code, lines = check(tmp_path)
        assert code == 2
        assert "cannot read" in "\n".join(lines)

    def test_the_emit_sink_sees_every_line(self, tmp_path, monkeypatch):
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": FRESH}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        printed: list[str] = []
        code, lines = check(_tree(tmp_path), emit = printed.append)
        assert code == 1
        assert printed == lines

class test_cli:
    def test_a_missing_workspace_file_is_two(self, tmp_path):
        assert same_day_pins.main(["--root", str(tmp_path)]) == 2

    def test_the_chest_command_shape_runs(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {"0.55.538": FRESH}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        root = _tree(tmp_path, WORKSPACE.replace('- "@celestia-island/hikari@0.55.532"', '- "@celestia-island/hikari@0.55.538"'))
        assert same_day_pins.main(["--root", str(root), "--window-minutes", "5"]) == 0
        assert "all pinned" in capsys.readouterr().out

    def test_the_command_is_registered(self):
        assert COMMANDS["same-day-pins"] == "celestia_devtools.lint.same_day_pins"

    def test_the_parser_is_stdlib_only(self):
        # No PyYAML / requests: the lockfile is generated and its shapes are
        # fixed, and the point of the narrow regexes is that the check runs
        # anywhere python3 does (the chest workflow runs it on a bare runner).
        source = Path(same_day_pins.__file__).read_text(encoding = "utf-8")
        assert "import yaml" not in source
        assert "import requests" not in source
        assert json.loads('{"time": {}}') == {"time": {}}
