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
  L14394-shape case goes green.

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
from celestia_devtools.lint.same_day_pins import _selector_pins, check, lock_celestia_versions, lock_celestia_versions_text, packages_section, parse_workspace, prune_candidates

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

    def test_one_registry_request_per_package(self, tmp_path, monkeypatch):
        # Preserved from the chest script: two versions of one package must not
        # cost two requests (the packument carries every publish time).
        atomic = "packages:\n\n" + "  '@celestia-island/hikari@0.55.538':\n    resolution: {integrity: sha512-x}\n\n" + "  '@celestia-island/hikari@0.55.532':\n    resolution: {integrity: sha512-w}\n\n" + "  '@celestia-island/kirino@0.12.0':\n    resolution: {integrity: sha512-z}\n"
        fetch = _registry({"@celestia-island/hikari": {"0.55.538": OLD, "0.55.532": OLD}, "@celestia-island/kirino": {"0.12.0": OLD}})
        monkeypatch.setattr(same_day_pins, "_fetch_json", fetch)
        check(_tree(tmp_path, lock = atomic))
        # Two hikari versions, ONE request: the packument carries every time.
        assert same_day_pins._fetch_json.seen == ["@celestia-island/hikari", "@celestia-island/kirino"]

    def test_a_registry_failure_warns_and_skips(self, tmp_path, monkeypatch):
        # Fail-open by design (a registry outage must not red every merge), and
        # the WARN line is the evidence that the green line did not cover it.
        def boom(url: str) -> dict:
            raise OSError("registry unreachable")

        monkeypatch.setattr(same_day_pins, "_fetch_json", boom)
        code, lines = check(_tree(tmp_path))
        assert code == 0
        assert any(line.startswith("WARN: registry query failed") for line in lines)

    def test_a_version_with_no_publish_time_warns_and_skips(self, tmp_path, monkeypatch):
        monkeypatch.setattr(same_day_pins, "_fetch_json", _registry({"@celestia-island/hikari": {}, "@celestia-island/kirino": {"0.12.0": OLD}}))
        code, lines = check(_tree(tmp_path))
        assert code == 0
        assert any("has no registry publish time" in line for line in lines)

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
