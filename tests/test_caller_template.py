"""Pin the generated commit-lint caller to the org-wide canonical bytes.

*Why this exists:* on 2026-09-15 the org unified all 42 caller files byte-for-byte
(273 B, sha256 ``106a93d0…``). The generator here is the only other producer of that
file — ``celestia-devtools init --with-workflows`` (and ``--force``, which rewrites an
existing file unconditionally). Before this guard the template still emitted the older
variant without ``ready_for_review``, so running ``init --force --with-workflows`` over
a unified repository silently reverted it, and a draft PR flipped to "ready for review"
produced no lint run at all — the §8.3.6 deadlock: the required check never appears and
the merge is refused. A template nobody compares against the fleet is a regression vector,
so these tests fail the moment the constant drifts.

*2026-09-26 lane migration:* the canonical bytes became the lane-carrying form
(1170 B, sha256 ``620d511f…``, byte-identical to the shittim-chest production caller
that already serves the check through ``vars.LINT_RUNNER``/``vars.LINT_LANE``). The
pre-lane 273 B bytes live on as ``WORKFLOW_COMMIT_LINT_LEGACY`` — the audit reports
them as a *warning* so the fleet can regenerate repo by repo instead of going 38-red
in one wave. These tests pin both constants, and pin that they stay distinct.
"""

from __future__ import annotations
import hashlib
from pathlib import Path
import yaml
from celestia_devtools.repo import init
from celestia_devtools.repo.init import (OPT_IN_GATES, PINNED_DEVTOOLS_REF, TEMPLATE_SOURCES, workflow_drift_problems, WORKFLOW_CI_CACHE, WORKFLOW_CNB_OVERFLOW, WORKFLOW_COMMIT_LINT, WORKFLOW_COMMIT_LINT_LEGACY, WORKFLOW_COMMIT_LINT_NO_PERMS, WORKFLOW_FAMILY_VERSIONS, WORKFLOW_P0_GATE, WORKFLOW_PR_TITLE_CHECK, WORKFLOW_RELEASE_NOTES, WORKFLOW_RULES_LINT, WORKFLOW_VERIFY_VERSIONS, _T_COMMIT_LINT, _T_COMMIT_LINT_PRE_L183, _ensure_workflows, caller_render_state, render_caller, unpinned_caller_warnings, WORKFLOW_DEPSPEC_LINT, WORKFLOW_DEPSPEC_LINT_ADVISORY)

#: sha256 of the canonical caller shipped in celestia-island repositories: the
#: lane-carrying form **plus** the explicit `permissions` grant, rendered at the
#: pinned devtools ref (P2-3). A caller that withholds `pull-requests: read`
#: makes the reusable lint fail as `startup_failure` (zero jobs) — the required
#: check never reports, and a protected repository cannot be merged. Thirty
#: repositories were missed when the org default token permissions were
#: tightened on 2026-10-02.
CANONICAL_SHA256 = "69d003530ae50f5c09f3b7cc3c80578578c9eb0cbbf5e83015482f9d3f76a85a"
CANONICAL_BYTES = 1830

#: sha256 of the **master render** — the floating escape-hatch form. Since the
#: L183 dead-condition sweep (2026-11-19) pruned the dead ``pull_request``
#: halves, this is NO LONGER the fleet comparator: repositories that have not
#: regenerated carry the pre-sweep bytes, and that comparison moved to
#: :data:`LEGACY_TEMPLATE_VARIANTS` (pinned as FLEET_PRE_L183_* below), which
#: keeps them classified as ``stale`` (warning) instead of ``drifted`` (error).
MASTER_SHA256 = "1c657e6aa0e3476d842d3af15dba7f385c562e661df219732982f56704dac18e"
MASTER_BYTES = 1735

#: The anchor the un-regenerated fleet actually sits on. This is a HISTORICAL
#: FACT about the fleet, not the current :data:`PINNED_DEVTOOLS_REF`: advancing
#: the anchor (2026-12-12, to carry the npm-lock track) never moves it, or the
#: comparator stops describing any bytes a repository carries. The fleet's
#: 24 pre-L183 files sit on four anchors: 8 here, 8 on bcf5ed8f (older than
#: this one), 4 on 49134463 and 4 on a3c89304 (both NEWER than this one).
#: MUT: fleet-anchor-moved -- rendering the fleet bytes at the current pin
#: reds test_pre_l183_at_pin_hashes_to_the_fleet_canonical.
FLEET_PRE_L183_REF = "c45f1881e00cb55d0a2a1fcf57b28734ece119bb"

#: The bytes the un-regenerated fleet carries today: the PRE-L183 template
#: (dead PR halves intact), whether rendered at the fleet's anchor or at
#: ``master``. While any repository still shows these hashes, the legacy variant
#: table is load-bearing — removing it would flip the whole fleet to "drifted".
FLEET_PRE_L183_SHA256 = "45199f88332f4ddcf382293e981760585cdc881f4b3dd6211cf2ca3b6e5ced29"
FLEET_PRE_L183_BYTES = 1865
FLEET_PRE_L183_MASTER_SHA256 = "727a3e9c17f29c436bdc1dc11653dd0b50f8dc3c12646f98fb7bc1e3e2de442e"

#: The lane-carrying template without the grant (2026-09-26 → 2026-10-06): audit
#: reports it as a warning, because the check still cannot start.
NO_PERMS_SHA256 = "620d511f256c4b73522b75beecc33509aa1401d2ca808efacde866b03126f75f"
NO_PERMS_BYTES = 1170

#: The pre-lane canonical (2026-09-15 → 2026-09-26): audit-only migration marker.
LEGACY_SHA256 = "106a93d0ca2bb1db223ef0fc82b72a53a58ea0ebcbd44bbd2eb8539be8b27342"
LEGACY_BYTES = 273

def _on(doc):
    """``on`` parses as the boolean ``True`` under YAML 1.1 loaders."""
    return doc.get("on") or doc.get(True)

class test_canonical_bytes:
    def test_template_hashes_to_the_canonical_file(self):
        assert hashlib.sha256(WORKFLOW_COMMIT_LINT.encode()).hexdigest() == CANONICAL_SHA256

    def test_template_length_matches_the_fleet(self):
        assert len(WORKFLOW_COMMIT_LINT.encode()) == CANONICAL_BYTES

    def test_template_ends_with_a_single_newline(self):
        assert WORKFLOW_COMMIT_LINT.endswith("pr: ${{ inputs.pr }}\n")
        assert not WORKFLOW_COMMIT_LINT.endswith("\n\n")

class test_master_render_is_pinned:
    """The master render is hash-pinned (P2-3 discipline).

    Since the L183 sweep the fleet comparator lives in
    :data:`LEGACY_TEMPLATE_VARIANTS` (see ``test_pre_l183_render_matches_the_fleet``);
    this pin only guards the escape-hatch form against accidental template
    edits outside a deliberate regeneration wave.
    """

    def test_master_render_hash_is_pinned(self):
        assert hashlib.sha256(render_caller(_T_COMMIT_LINT, "master").encode()).hexdigest() == MASTER_SHA256

    def test_master_render_length_is_pinned(self):
        assert len(render_caller(_T_COMMIT_LINT, "master").encode()) == MASTER_BYTES

    def test_master_render_is_distinct_from_canonical(self):
        assert render_caller(_T_COMMIT_LINT, "master") != WORKFLOW_COMMIT_LINT

class test_pre_l183_render_matches_the_fleet:
    """The pre-L183 template rendered at the fleet's refs IS today's fleet bytes.

    Until every repository regenerates, the fleet carries these bytes and
    :func:`caller_render_state` must classify them as generator-owned ``stale``
    — this is the comparator that keeps the migration warning-only.
    """

    def test_pre_l183_at_pin_hashes_to_the_fleet_canonical(self):
        assert hashlib.sha256(render_caller(_T_COMMIT_LINT_PRE_L183, FLEET_PRE_L183_REF).encode()).hexdigest() == FLEET_PRE_L183_SHA256

    def test_pre_l183_at_pin_keeps_the_fleet_length(self):
        assert len(render_caller(_T_COMMIT_LINT_PRE_L183, FLEET_PRE_L183_REF).encode()) == FLEET_PRE_L183_BYTES

    def test_pre_l183_master_render_hashes_to_the_fleet_master(self):
        assert hashlib.sha256(render_caller(_T_COMMIT_LINT_PRE_L183, "master").encode()).hexdigest() == FLEET_PRE_L183_MASTER_SHA256

    def test_pre_l183_bytes_classify_as_stale_not_drifted(self):
        """The load-bearing property: fleet bytes classify as 'stale', not 'drifted'.

        Rendered at the four anchors the fleet REALLY carries (see
        FLEET_PRE_L183_REF) -- plus ``master``. Rendering at
        PINNED_DEVTOOLS_REF instead would test bytes no repository has (the
        2026-12-12 regression: advancing the anchor silently emptied this
        guard while the suite stayed green).
        """

        # MUT: legacy-variant-narrowed -- matching the legacy table only at the
        # current pin and master reds this; on the real fleet it turns 20
        # files from a warning into a hard error and 4 more into drifted.
        for ref in (FLEET_PRE_L183_REF, "bcf5ed8f3caebe8dbf0a528ab9deecb6d42cf211", "49134463680b4b8ae22b11de0b498c460652d3a9", "a3c8930472eb96fa93f533e06d96bd224ccb75c4", "master"):
            fleet_text = render_caller(_T_COMMIT_LINT_PRE_L183, ref)
            state, found = caller_render_state(fleet_text, _T_COMMIT_LINT)
            assert (state, found) == ("stale", ref)

class test_ref_rendering:
    """The render mechanism behind both the generator and the classifiers."""

    def test_markers_never_leak_into_rendered_output(self):
        for source in TEMPLATE_SOURCES.values():
            for ref in (PINNED_DEVTOOLS_REF, "master", "v2099.1", "0123456789abcdef0123456789abcdef01234567"):
                assert "__DEVTOOLS_REF" not in render_caller(source, ref)

    def test_pinned_render_passes_the_ref_to_the_callee(self):
        for filename in ("commit-msg-lint.yml", "ci-cache.yml", "pr-title-check.yml", "family-versions.yml", "verify-versions.yml", "rules-lint.yml", "release-notes.yml"):
            job = yaml.safe_load(render_caller(TEMPLATE_SOURCES[filename], PINNED_DEVTOOLS_REF))["jobs"]
            body = next(iter(job.values()))
            assert body["uses"].endswith("@" + PINNED_DEVTOOLS_REF), filename
            assert body["with"]["devtools-ref"] == PINNED_DEVTOOLS_REF, filename

    def test_master_render_passes_no_devtools_ref(self):
        for filename in TEMPLATE_SOURCES:
            body = next(iter(yaml.safe_load(render_caller(TEMPLATE_SOURCES[filename], "master"))["jobs"].values()))
            assert "devtools-ref" not in (body.get("with") or {}), filename

    def test_p0_gate_and_cnb_pins_do_not_pass_the_ref(self):
        """p0-gate reads the live ledger from master by design; cnb never fetches devtools."""

        for filename in ("p0-gate.yml", "cnb-overflow-lane.yml"):
            body = next(iter(yaml.safe_load(render_caller(TEMPLATE_SOURCES[filename], PINNED_DEVTOOLS_REF))["jobs"].values()))
            assert body["uses"].endswith("@" + PINNED_DEVTOOLS_REF), filename
            assert "devtools-ref" not in (body.get("with") or {}), filename

    def test_classification_matrix(self, tmp_path):
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        source = TEMPLATE_SOURCES["ci-cache.yml"]

        for name, text in (("clean", render_caller(source, PINNED_DEVTOOLS_REF)), ("fleet-master", render_caller(source, "master")), ("stale", render_caller(source, "v2026.9")), ("drifted", render_caller(source, PINNED_DEVTOOLS_REF) + "# hand edit\n")):
            state, ref = caller_render_state(text, source)
            assert (state, ref) == {"clean": ("clean", PINNED_DEVTOOLS_REF), "fleet-master": ("master", "master"), "stale": ("stale", "v2026.9"), "drifted": ("drifted", PINNED_DEVTOOLS_REF)}[name], name

class test_unpinned_warnings:
    """The migration-period judgement: floating/stale callers warn, never fail."""

    def _stage(self, tmp_path, ref):
        workflows = tmp_path / "workflows"
        workflows.mkdir(exist_ok = True)

        for filename in ("commit-msg-lint.yml", "ci-cache.yml", "pr-title-check.yml"):
            (workflows / filename).write_text(render_caller(TEMPLATE_SOURCES[filename], ref), encoding = "utf-8")

        return workflows

    def test_fleet_stock_master_bytes_warn_without_failing(self, tmp_path):
        workflows = self._stage(tmp_path, "master")
        assert workflow_drift_problems(workflows) == []
        warnings = unpinned_caller_warnings(workflows)
        assert len(warnings) == 3
        assert all(("pins nothing" in w) for w in warnings)

    def test_pinned_callers_are_silent(self, tmp_path):
        workflows = self._stage(tmp_path, PINNED_DEVTOOLS_REF)
        assert unpinned_caller_warnings(workflows) == []

    def test_stale_pin_names_the_refs(self, tmp_path):
        workflows = self._stage(tmp_path, "v2026.9")
        warnings = unpinned_caller_warnings(workflows)
        assert len(warnings) == 3
        assert all(("v2026.9" in w) and (PINNED_DEVTOOLS_REF in w) for w in warnings)

    def test_hand_written_master_caller_is_reported_too(self, tmp_path):
        """Files outside the template tables (style-lint adoption) count as well."""
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "style-lint.yml").write_text("jobs:\n  py-style:\n    uses: celestia-island/celestia-devtools/.github/workflows/style-lint.yml@master\n    with:\n      tool: py-style\n", encoding = "utf-8")
        (workflows / "pinned-style.yml").write_text("jobs:\n  py-style:\n    uses: celestia-island/celestia-devtools/.github/workflows/style-lint.yml@v2026.10\n", encoding = "utf-8")
        warnings = unpinned_caller_warnings(workflows)
        assert len(warnings) == 1
        assert "style-lint.yml" in warnings[0]

    def test_commented_out_uses_does_not_count(self, tmp_path):
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "notes.yml").write_text("# jobs:\n#   x:\n#     uses: celestia-island/celestia-devtools/.github/workflows/ci-cache.yml@master\n", encoding = "utf-8")
        assert unpinned_caller_warnings(workflows) == []

    def test_callee_definitions_are_skipped(self, tmp_path):
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "ci-cache.yml").write_text("on:\n  workflow_call: {}\njobs:\n  cache:\n    uses: celestia-island/celestia-devtools/.github/workflows/ci-cache.yml@master\n", encoding = "utf-8")
        assert unpinned_caller_warnings(workflows) == []

class test_ref_escape_hatch:
    """``--ref master`` regenerates the floating form for break-glass use."""

    def test_ref_master_writes_the_master_render(self, tmp_path):
        _ensure_workflows(tmp_path, force = True, ref = "master")
        written = (tmp_path / ".github" / "workflows" / "commit-msg-lint.yml").read_bytes()
        assert hashlib.sha256(written).hexdigest() == MASTER_SHA256

    def test_explicit_ref_writes_that_pin(self, tmp_path):
        _ensure_workflows(tmp_path, force = True, ref = "v2026.9")
        body = next(iter(yaml.safe_load((tmp_path / ".github" / "workflows" / "ci-cache.yml").read_text(encoding = "utf-8"))["jobs"].values()))
        assert body["uses"].endswith("@v2026.9")
        assert body["with"]["devtools-ref"] == "v2026.9"

def test_sha_ref_generates_sha_pinned_callers(monkeypatch, tmp_path):
    """Since the 2026-10-31 scheme ruling a 40-hex SHA is the canonical pin:
    the CLI accepts it and the generated callers carry it on BOTH layers
    (`uses:@<sha>` and `devtools-ref: <sha>` where the template passes it)."""
    monkeypatch.chdir(tmp_path)
    sha = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setattr("sys.argv", ["init", "--with-workflows", "--ref", sha])

    # Return-code assertion only: the shared logger emits through a worker
    # thread, so captured-stream assertions on it are racy by design
    # (see test_init_check.py).
    assert init.main() == 0
    trio = tmp_path / ".github" / "workflows"
    assert trio.exists(), "a SHA ref must generate callers (it used to be rejected before the clone lanes could bootstrap one)"

    for filename in ("commit-msg-lint.yml", "ci-cache.yml", "pr-title-check.yml"):
        body = next(iter(yaml.safe_load((trio / filename).read_text(encoding = "utf-8"))["jobs"].values()))
        assert body["uses"].endswith("@" + sha), filename

class test_legacy_bytes:
    """The pre-lane template: the audit's migration marker, frozen on purpose.

    ``_canonical_caller_findings`` reports exactly these bytes as a warning, so a
    stray edit to the legacy constant would silently re-classify the un-migrated
    fleet as hand-edited (error) — or worse, make legacy equal canonical and kill
    the migration signal entirely.
    """

    def test_legacy_hashes_to_the_historical_file(self):
        assert (hashlib.sha256(WORKFLOW_COMMIT_LINT_LEGACY.encode()).hexdigest() == LEGACY_SHA256)

    def test_legacy_length_is_the_pre_lane_fleet(self):
        assert len(WORKFLOW_COMMIT_LINT_LEGACY.encode()) == LEGACY_BYTES

    def test_legacy_is_distinct_from_canonical(self):
        assert WORKFLOW_COMMIT_LINT != WORKFLOW_COMMIT_LINT_LEGACY

    def test_canonical_carries_the_lane_passthrough(self):
        """The whole point of the migration: canonical must express the lane vars."""
        assert "vars.LINT_RUNNER" in WORKFLOW_COMMIT_LINT
        assert "vars.LINT_LANE" in WORKFLOW_COMMIT_LINT
        assert "vars.LINT_RUNNER" not in WORKFLOW_COMMIT_LINT_LEGACY

class test_no_perms_bytes:
    """The lane-carrying template that predates the permission grant.

    ``_canonical_caller_findings`` reports exactly these bytes as a warning, so a
    stray edit here would re-classify thirty fixed repositories as hand-edited
    (error) — or, worse, make it equal canonical and remove the migration signal
    that tells the fleet to regenerate.
    """

    def test_hashes_to_the_pre_grant_file(self):
        assert (hashlib.sha256(WORKFLOW_COMMIT_LINT_NO_PERMS.encode()).hexdigest() == NO_PERMS_SHA256)

    def test_length_is_the_pre_grant_fleet(self):
        assert len(WORKFLOW_COMMIT_LINT_NO_PERMS.encode()) == NO_PERMS_BYTES

    def test_carries_the_lane_passthrough_but_not_the_grant(self):
        assert "vars.LINT_RUNNER" in WORKFLOW_COMMIT_LINT_NO_PERMS
        assert "permissions" not in WORKFLOW_COMMIT_LINT_NO_PERMS
        assert "permissions" in WORKFLOW_COMMIT_LINT

    def test_distinct_from_both_other_forms(self):
        assert WORKFLOW_COMMIT_LINT_NO_PERMS not in (WORKFLOW_COMMIT_LINT, WORKFLOW_COMMIT_LINT_LEGACY)

class test_permission_grant:
    """The grant is the fix for the 2026-10-02 regression: without it the called
    workflow cannot start, the required check never reports, and a repository with
    `enforce_admins` on cannot be merged by anyone."""

    def test_canonical_grants_exactly_what_the_callee_declares(self):
        doc = yaml.safe_load(WORKFLOW_COMMIT_LINT)
        assert doc["permissions"] == {"contents": "read", "pull-requests": "read"}

    def test_grant_is_workflow_level(self):
        """A job-level grant would not cover the reusable call's own resolution."""
        doc = yaml.safe_load(WORKFLOW_COMMIT_LINT)
        assert "permissions" not in doc["jobs"]["lint-commits"]

class test_trigger_shape:
    """The 2026-11-06 trigger policy: CI never runs on a pull request.

    The commit-message lane is PR metadata, so it keeps only the manual entry —
    with the `pr` input that makes a dispatched run able to name its target. The
    format itself is held by review plus the squash subject.
    """

    def test_no_pull_request_trigger(self):
        assert "pull_request" not in _on(yaml.safe_load(WORKFLOW_COMMIT_LINT))

    def test_no_pull_request_target_trigger(self):
        assert "pull_request_target" not in _on(yaml.safe_load(WORKFLOW_COMMIT_LINT))

    def test_no_merge_group_trigger(self):
        assert "merge_group" not in _on(yaml.safe_load(WORKFLOW_COMMIT_LINT))

    def test_no_push_trigger(self):
        """Lint is not a master-post-processing step either."""
        assert "push" not in _on(yaml.safe_load(WORKFLOW_COMMIT_LINT))

    def test_workflow_dispatch_is_the_only_trigger(self):
        assert list(_on(yaml.safe_load(WORKFLOW_COMMIT_LINT))) == ["workflow_dispatch"]

    def test_dispatch_declares_the_pr_input(self):
        """Without it a dispatched run cannot name the pull request it judges."""
        inputs = _on(yaml.safe_load(WORKFLOW_COMMIT_LINT))["workflow_dispatch"]["inputs"]
        assert inputs["pr"]["required"] is True

    def test_per_ref_concurrency(self):
        """One in-flight lint per ref (ci-ops 8.3.3, reworded for L183).

        The pre-L183 group's ``pull_request.number`` half was dead from the
        2026-11-06 dispatch-only policy on; the group now says plainly what
        always evaluated: one lane per ref, dispatch re-runs cancel their own
        predecessors.
        """
        doc = yaml.safe_load(WORKFLOW_COMMIT_LINT)
        assert doc["concurrency"] == {"group": "${{ github.workflow }}-${{ github.ref }}", "cancel-in-progress": True}

class test_caller_job_shape:
    def test_job_carries_only_uses_and_with(self):
        """A caller job accepts nine legal keys; this one uses ``uses`` + ``with``.

        The ``with`` block is the lane passthrough (2026-09-26): anything else —
        ``timeout-minits`` in particular — makes the whole file invalid.
        """
        job = yaml.safe_load(WORKFLOW_COMMIT_LINT)["jobs"]["lint-commits"]
        assert list(job) == ["uses", "with"]

    def test_job_has_no_timeout_minutes(self):
        """The key is illegal on ``uses:`` jobs — GitHub then runs zero jobs (§8.1)."""
        text = yaml.safe_load(WORKFLOW_COMMIT_LINT)["jobs"]["lint-commits"]
        assert "timeout-minutes" not in text

    def test_job_calls_the_shared_reusable_workflow(self):
        job = yaml.safe_load(WORKFLOW_COMMIT_LINT)["jobs"]["lint-commits"]
        assert job["uses"] == ("celestia-island/celestia-devtools/.github/workflows/commit-msg-lint.yml@" + PINNED_DEVTOOLS_REF)

    def test_job_passes_the_pin_to_the_bootstrap(self):
        """P2-3: the pin must reach the callee's runtime fetch, not just its file."""
        job = yaml.safe_load(WORKFLOW_COMMIT_LINT)["jobs"]["lint-commits"]
        assert job["with"]["devtools-ref"] == PINNED_DEVTOOLS_REF

class test_lane_passthrough:
    """The 2026-09-26 canonical additions: dispatch fallback + lane variables.

    Without these, moving the single required check off the (broken) hosted lane
    required editing every repository's tree — the W-2 "one lane of rescue" defect.
    """

    def test_workflow_dispatch_declares_required_pr_input(self):
        dispatch = _on(yaml.safe_load(WORKFLOW_COMMIT_LINT))["workflow_dispatch"]
        assert dispatch["inputs"]["pr"]["required"] is True

    def test_runner_defaults_to_hosted_and_reads_the_repo_variable(self):
        job = yaml.safe_load(WORKFLOW_COMMIT_LINT)["jobs"]["lint-commits"]
        assert job["with"]["runner"] == "${{ vars.LINT_RUNNER || '[\"ubuntu-latest\"]' }}"

    def test_lane_defaults_to_hosted_and_reads_the_repo_variable(self):
        job = yaml.safe_load(WORKFLOW_COMMIT_LINT)["jobs"]["lint-commits"]
        assert job["with"]["lane"] == "${{ vars.LINT_LANE || 'hosted' }}"

    def test_pr_passthrough_feeds_the_dispatch_fallback(self):
        job = yaml.safe_load(WORKFLOW_COMMIT_LINT)["jobs"]["lint-commits"]
        assert job["with"]["pr"] == "${{ inputs.pr }}"

class test_generated_file:
    def test_writer_emits_the_canonical_bytes(self, tmp_path):
        _ensure_workflows(tmp_path)
        written = (tmp_path / ".github" / "workflows" / "commit-msg-lint.yml").read_bytes()
        assert written == WORKFLOW_COMMIT_LINT.encode()
        assert hashlib.sha256(written).hexdigest() == CANONICAL_SHA256

    def test_force_rewrites_to_the_canonical_bytes(self, tmp_path):
        """``--force`` overwrites an existing file; that rewrite must land on canonical."""
        target = tmp_path / ".github" / "workflows" / "commit-msg-lint.yml"
        target.parent.mkdir(parents = True)
        target.write_text("name: stale\n", encoding = "utf-8")
        _ensure_workflows(tmp_path, force = True)
        assert hashlib.sha256(target.read_bytes()).hexdigest() == CANONICAL_SHA256

    def test_existing_file_is_left_alone_without_force(self, tmp_path):
        target = tmp_path / ".github" / "workflows" / "commit-msg-lint.yml"
        target.parent.mkdir(parents = True)
        target.write_text("name: mine\n", encoding = "utf-8")
        _ensure_workflows(tmp_path)
        assert target.read_text(encoding = "utf-8") == "name: mine\n"

#: The callee this repository hosts: the reusable workflow the template's ``uses:`` resolves to.
REPO_ROOT = Path(__file__).resolve().parents[1]
CALLEE_PATH = REPO_ROOT / ".github" / "workflows" / "commit-msg-lint.yml"

def _callee():
    return yaml.safe_load(CALLEE_PATH.read_text(encoding = "utf-8"))

class test_callee_matches_the_template:
    """Two files must agree on the trigger: the caller (copied into 42 repositories) and the
    callee this repository hosts.

    Nothing compared them. The caller's template could gain an event — or the callee could
    drop one — and the caller's jobs would simply never start, with the caller file still
    byte-identical to the canonical bytes and every other guard green. Only the trigger has
    to match: the callee additionally declares ``workflow_call`` and carries ``runs-on`` /
    ``steps`` the caller must never have.
    """

    def test_callee_file_is_present(self):
        assert CALLEE_PATH.is_file(), f"missing callee workflow: {CALLEE_PATH}"

    def test_neither_side_declares_a_pull_request_trigger(self):
        """The 2026-11-06 policy is repo-wide: the callee dropped it in #264."""
        assert "pull_request" not in _on(_callee())
        assert "pull_request" not in _on(yaml.safe_load(WORKFLOW_COMMIT_LINT))

    def test_callee_still_accepts_the_call(self):
        """A caller whose event the callee cannot serve never starts a job."""
        assert "workflow_call" in _on(_callee())
        assert "workflow_dispatch" in _on(_callee())

class test_cache_policy_caller_template:
    """The second generated caller: same discipline as the commit-lint one.

    It is written from the same generator (`init --with-workflows`), so it carries the same
    regression risk -- a template nobody compares against the fleet silently reverts the
    wiring on the next `--force` run. These pin the shape the gate needs, without pinning a
    hash: the file is new, so there is no fleet of byte-identical copies to match yet.
    """

    def test_uses_the_shared_workflow_at_the_pin(self):
        doc = yaml.safe_load(WORKFLOW_CI_CACHE)
        job = doc["jobs"]["cache-policy"]
        assert job["uses"] == ("celestia-island/celestia-devtools/.github/workflows/ci-cache.yml@" + PINNED_DEVTOOLS_REF)
        assert job["with"]["devtools-ref"] == PINNED_DEVTOOLS_REF

    def test_runs_on_master_pushes(self):
        """A basic check runs after the squash merge, never on the pull request."""
        on = _on(yaml.safe_load(WORKFLOW_CI_CACHE))
        assert on["push"]["branches"] == ["master"]

    def test_is_dispatchable(self):
        assert "workflow_dispatch" in _on(yaml.safe_load(WORKFLOW_CI_CACHE))

    def test_no_pull_request_trigger(self):
        on = _on(yaml.safe_load(WORKFLOW_CI_CACHE))
        assert "pull_request" not in on
        assert "merge_group" not in on

    def test_caller_job_carries_only_uses_and_with(self):
        """A caller job accepts nine keys; anything else makes the whole file invalid.

        `timeout-minutes` is the specific trap here: it is not a caller key, and adding it
        makes GitHub reject the file without creating a job at all. `with` carries only
        the pin passthrough (P2-3).
        """
        job = yaml.safe_load(WORKFLOW_CI_CACHE)["jobs"]["cache-policy"]
        assert set(job) == {"uses", "with"}
        assert set(job["with"]) == {"devtools-ref"}

    def test_generator_writes_both_callers(self, tmp_path: Path):
        _ensure_workflows(tmp_path)
        written = sorted(p.name for p in (tmp_path / ".github" / "workflows").iterdir())
        assert written == ["ci-cache.yml", "commit-msg-lint.yml", "pr-title-check.yml"]
        assert (tmp_path / ".github" / "workflows" / "ci-cache.yml").read_text(encoding = "utf-8") == WORKFLOW_CI_CACHE

    def test_generator_does_not_overwrite_without_force(self, tmp_path: Path):
        workflows = tmp_path / ".github" / "workflows"
        workflows.mkdir(parents = True)
        (workflows / "ci-cache.yml").write_text("hand-edited\n", encoding = "utf-8")
        _ensure_workflows(tmp_path)
        assert (workflows / "ci-cache.yml").read_text(encoding = "utf-8") == "hand-edited\n"

class test_pr_title_caller_template:
    """The third generated caller, added 2026-09-20.

    It had no template before that, which is why 21 repositories carried a hand-written copy
    whose `types` omitted `synchronize`: a push to an existing PR never re-ran the title
    check, and because it is a required check the merge then waited for a result that was
    never produced.
    """

    def test_uses_the_shared_workflow_at_the_pin(self):
        doc = yaml.safe_load(WORKFLOW_PR_TITLE_CHECK)
        job = doc["jobs"]["pr-title-check"]
        assert job["uses"] == ("celestia-island/celestia-devtools/.github/workflows/pr-title-check.yml@" + PINNED_DEVTOOLS_REF)
        assert job["with"]["devtools-ref"] == PINNED_DEVTOOLS_REF

    def test_no_pull_request_trigger(self):
        """PR metadata no longer runs on the pull request (2026-11-06 policy)."""
        on = _on(yaml.safe_load(WORKFLOW_PR_TITLE_CHECK))
        assert "pull_request" not in on
        assert "merge_group" not in on

    def test_is_dispatchable(self):
        assert list(_on(yaml.safe_load(WORKFLOW_PR_TITLE_CHECK))) == ["workflow_dispatch"]

    def test_caller_job_carries_only_uses_and_with(self):
        job = yaml.safe_load(WORKFLOW_PR_TITLE_CHECK)["jobs"]["pr-title-check"]
        assert set(job) == {"uses", "with"}
        assert set(job["with"]) == {"devtools-ref"}

    def test_per_ref_concurrency(self):
        """Mirror of the commit-msg caller: one in-flight title check per ref.

        The hikari line ran the PR-keyed block in production for two months
        (2026-08-31 #333 onward) before it was absorbed here — including 16
        cancelled runs in October with zero merge-blocked cases. Under the
        2026-11-06 dispatch-only policy the PR half never evaluated (L183);
        the group now names the ref it always fell back to.
        """
        doc = yaml.safe_load(WORKFLOW_PR_TITLE_CHECK)
        assert doc["concurrency"] == {"group": "${{ github.workflow }}-${{ github.ref }}", "cancel-in-progress": True}

    def test_callee_and_caller_agree_on_the_policy(self):
        """Neither side may re-introduce a pull-request trigger."""
        callee = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github/workflows/pr-title-check.yml").read_text(encoding = "utf-8"))
        assert "pull_request" not in _on(callee)
        assert "pull_request" not in _on(yaml.safe_load(WORKFLOW_PR_TITLE_CHECK))

    def test_generator_writes_all_three_callers(self, tmp_path: Path):
        _ensure_workflows(tmp_path)
        written = sorted(p.name for p in (tmp_path / ".github" / "workflows").iterdir())
        assert written == ["ci-cache.yml", "commit-msg-lint.yml", "pr-title-check.yml"]

# ── Opt-in gate callers (2026-10-24) ─────────────────────────────────────────
#
# Six gates had NO template until this wave, so every adopting repository wrote
# its caller by hand: `pr-title-check` lost `synchronize` in five of them,
# `cnb-overflow` never carried the lane passthrough, and the one repository an
# open P0 actually covered (evernight) never adopted `p0-gate` at all. These
# tests pin the generated bytes and the opt-in contract that keeps a repository
# from being handed gates it cannot pass.
_OPT_IN = {"p0": WORKFLOW_P0_GATE, "family": WORKFLOW_FAMILY_VERSIONS, "verify": WORKFLOW_VERIFY_VERSIONS, "rules": WORKFLOW_RULES_LINT, "release-notes": WORKFLOW_RELEASE_NOTES, "cnb": WORKFLOW_CNB_OVERFLOW, "depspec": WORKFLOW_DEPSPEC_LINT, "depspec-advisory": WORKFLOW_DEPSPEC_LINT_ADVISORY}

def test_opt_in_registry_matches_the_templates():
    assert set(OPT_IN_GATES) == set(_OPT_IN)

    for gate, (filename, template, _label) in OPT_IN_GATES.items():
        assert _OPT_IN[gate] is template
        assert filename.endswith(".yml")

def test_every_opt_in_caller_is_canonicalisable_and_valid_yaml():
    # `ci-audit` compares callers byte-for-byte, so the templates must be the
    # exact bytes a repository is expected to carry: valid YAML, one `uses:`
    # into this repository, at the pinned ref — and the pin passthrough for
    # every gate whose callee fetches devtools at runtime (p0-gate reads the
    # live ledger from master and cnb-overflow never fetches, so those two
    # pin the workflow file only).
    for gate, template in _OPT_IN.items():
        parsed = yaml.safe_load(template)
        (job_id, job), = parsed["jobs"].items()
        assert job["uses"] == ("celestia-island/celestia-devtools/.github/workflows/" f"{job['uses'].rsplit('/', 1)[-1]}"), gate
        assert job["uses"].endswith("@" + PINNED_DEVTOOLS_REF), gate

        if gate in ("p0", "cnb"):
            assert "devtools-ref" not in (job.get("with") or {}), gate
        else:
            assert job["with"]["devtools-ref"] == PINNED_DEVTOOLS_REF, gate

def test_no_gate_caller_runs_on_a_pull_request():
    # 2026-11-06: the whole caller family moved off pull_request. A gate that
    # still declares it would spend farm time on every push to every PR.
    for gate in ("family", "verify", "rules", "cnb", "p0"):
        on = yaml.safe_load(_OPT_IN[gate])[True]
        assert "pull_request" not in on, gate
        assert "merge_group" not in on, gate
        assert "workflow_dispatch" in on, gate

def test_p0_gate_is_dispatch_only():
    # The acknowledgment used to arrive via a PR-body edit; with PR triggers gone
    # the gate is exercised by hand, so it must stay dispatchable.
    on = yaml.safe_load(WORKFLOW_P0_GATE)[True]
    assert "pull_request" not in on
    assert "workflow_dispatch" in on

def test_release_notes_keeps_its_write_permission():
    # The callee patches the release body; a caller that withholds
    # `contents: write` makes the job fail as startup_failure.
    parsed = yaml.safe_load(WORKFLOW_RELEASE_NOTES)
    assert parsed["jobs"]["release-notes"]["permissions"] == {"contents": "write"}

def test_cnb_caller_declares_the_permissions_the_callee_needs():
    parsed = yaml.safe_load(WORKFLOW_CNB_OVERFLOW)
    assert parsed["permissions"] == {"statuses": "write", "actions": "read"}
    assert parsed["jobs"]["lane"]["secrets"] == "inherit"
    assert parsed["jobs"]["lane"]["with"]["target_repo"] == ("${{ github.event.repository.name }}")

def test_init_writes_only_the_three_required_callers_by_default(tmp_path):
    _ensure_workflows(tmp_path)
    written = sorted(p.name for p in (tmp_path / ".github/workflows").iterdir())
    assert written == ["ci-cache.yml", "commit-msg-lint.yml", "pr-title-check.yml"]

def test_init_writes_an_opt_in_gate_only_when_asked(tmp_path):
    _ensure_workflows(tmp_path, gates = ("p0", "verify"))
    written = sorted(p.name for p in (tmp_path / ".github/workflows").iterdir())
    assert written == ["ci-cache.yml", "commit-msg-lint.yml", "p0-gate.yml", "pr-title-check.yml", "verify-versions.yml"]
    assert (tmp_path / ".github/workflows/p0-gate.yml").read_bytes() == (WORKFLOW_P0_GATE.encode())

def test_opt_in_gate_respects_force(tmp_path):
    _ensure_workflows(tmp_path, gates = ("family",))
    target = tmp_path / ".github/workflows/family-versions.yml"
    target.write_text("hand-edited\n", encoding = "utf-8")
    _ensure_workflows(tmp_path, gates = ("family",))
    assert target.read_text(encoding = "utf-8") == "hand-edited\n"
    _ensure_workflows(tmp_path, gates = ("family",), force = True)
    assert target.read_bytes() == WORKFLOW_FAMILY_VERSIONS.encode()

def test_the_p0_gate_caller_cannot_collide_with_the_callee_concurrency_group():
    """A callee's `concurrency` is evaluated in the CALLER's context.

    When the generated caller used the literal group `p0-gate-${{ github.ref }}`
    — the same string the callee declares — the callee's group resolved to the
    caller's group, `cancel-in-progress` killed the run that invoked it, and the
    caller completed as a failure with zero jobs. GitHub surfaces that as
    "workflow file issue", so the first adopter (evernight) read it as a broken
    template and hand-wrote a different shape. Two invariants keep that from
    coming back: the ref is `master`, and the two groups are never the same
    expression.
    """
    caller = yaml.safe_load(WORKFLOW_P0_GATE)
    callee_path = Path(__file__).resolve().parent.parent / ".github/workflows/p0-gate.yml"
    callee = yaml.safe_load(callee_path.read_text(encoding = "utf-8"))

    caller_group = caller["concurrency"]["group"]
    callee_group = callee["concurrency"]["group"]
    assert caller_group != callee_group, ("the generated p0-gate caller must not reuse the callee's concurrency group: " "the callee evaluates it in the caller's context and cancels the very run " "that called it")
    # 2026-11-06: the gate no longer runs on pull requests at all, so the only
    # live entry is the dispatch one — which is what keeps it exercisable.
    assert "pull_request" not in caller[True]
    assert "workflow_dispatch" in caller[True]

def test_short_hex_ref_is_rejected_with_the_fix_in_the_message(monkeypatch, tmp_path):
    """R2 F2: a 7/12-hex pin would hit `git clone --branch` at runtime and die
    opaquely; the CLI rejects it and names the fix (use the full 40-hex SHA)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["init", "--with-workflows", "--ref", "0123456"])
    assert init.main() == 2
    assert not (tmp_path / ".github" / "workflows").exists()

class test_carry_over_inputs:
    """`--force` keeps the `with:` inputs a repository added beyond the template's.

    The 2026-12-12 anchor wave regenerated 42 repositories; 0721's
    `runner: '[\"ubuntu-latest\"]'` on verify-versions (#20: the hosted lane,
    so the trunk check cannot sit unseen on a busy farm) lived only in the
    file and was erased -- restored by hand afterwards. A survey after the
    wave found those two keys are the ONLY repo-specific inputs in the fleet,
    so this is the whole shape.
    """

    @staticmethod
    def _gate_for(filename):
        return next(g for g, v in OPT_IN_GATES.items() if v[0] == filename)

    def _regen(self, tmp_path, existing_extra, filename = "verify-versions.yml", ref = PINNED_DEVTOOLS_REF):
        # The gate follows the file: a helper hardcoded to one gate made the
        # cnb insertion-point test pass without ever regenerating cnb.
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents = True, exist_ok = True)
        target = wf / filename
        target.write_text(existing_extra, encoding = "utf-8")
        _ensure_workflows(tmp_path, force = True, gates = (self._gate_for(filename),), ref = ref)
        return target.read_text(encoding = "utf-8")

    def test_a_repo_specific_input_survives_regeneration(self, tmp_path):
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        existing = canonical + "      runner: '[\"ubuntu-latest\"]'\n"
        out = self._regen(tmp_path, existing)
        assert "      runner: '[\"ubuntu-latest\"]'\n" in out, out
        # ...and nothing else about the caller moved: strip the carried line
        # and the bytes are the template's.
        # MUT: carry-over-dropped -- writing the template unconditionally reds this.
        assert out.replace("      runner: '[\"ubuntu-latest\"]'\n", "") == canonical

    def test_a_templated_key_is_never_carried(self, tmp_path):
        # A stale value for a key the template renders would silently undo the
        # regeneration (an old devtools-ref is exactly the bug the pin exists
        # to prevent). The template wins.
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], "v2099.1")
        out = self._regen(tmp_path, canonical)
        # MUT: carry-over-overreaches -- carrying templated keys too reds this.
        assert ("v2099.1" not in out) and (PINNED_DEVTOOLS_REF in out)

    def test_a_fresh_caller_is_untouched(self, tmp_path):
        # Nothing on disk means nothing to carry: byte-identical to the template.
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents = True)
        _ensure_workflows(tmp_path, force = True, gates = ("verify",), ref = PINNED_DEVTOOLS_REF)
        # MUT: carry-on-fresh -- splicing anything into a fresh caller reds this.
        assert (wf / "verify-versions.yml").read_text(encoding = "utf-8") == render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)

    def test_comment_on_the_carried_line_is_kept(self, tmp_path):
        # The comment is the reason the input exists; a YAML round-trip would
        # drop it, which is why this is line-based.
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        existing = canonical + "      runner: '[\"ubuntu-latest\"]' # hosted lane (#20)\n"
        out = self._regen(tmp_path, existing)
        assert "# hosted lane (#20)" in out, out

    # ── shapes the first cut got wrong (rvcara, round 1) ──────────────────
    def test_the_master_escape_hatch_is_not_broken(self, tmp_path):
        # Two shapes, because the first cut broke only one of them. The lint
        # callers' master render KEEPS a with: block (runner / lane / pr): there
        # a genuine repo input still rides along, but the pinned `devtools-ref`
        # (which the floating form omits) must not -- carried, it read as
        # `drifted`. The other callers' master render has NO with: block at
        # all: there the first cut raised `max() arg is an empty sequence`
        # mid-loop and left the rest unregenerated.
        # MUT: carry-devtools-ref-into-master -- not forcing devtools-ref into
        # rendered_keys reds the lint half. MUT: carry-into-no-with-render --
        # dropping the `"    with:" not in rendered` guard reds the verify half
        # with that ValueError.
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents = True)
        pinned_lint = render_caller(TEMPLATE_SOURCES["commit-msg-lint.yml"], PINNED_DEVTOOLS_REF)
        (wf / "commit-msg-lint.yml").write_text(pinned_lint + "      extra: 1\n", encoding = "utf-8")
        pinned_verify = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        (wf / "verify-versions.yml").write_text(pinned_verify + "      runner: x\n", encoding = "utf-8")
        _ensure_workflows(tmp_path, force = True, gates = ("verify",), ref = "master")
        lint_out = (wf / "commit-msg-lint.yml").read_text(encoding = "utf-8")
        assert lint_out == (render_caller(TEMPLATE_SOURCES["commit-msg-lint.yml"], "master") + "      extra: 1\n")
        assert "devtools-ref" not in lint_out
        verify_out = (wf / "verify-versions.yml").read_text(encoding = "utf-8")
        # the master render of verify-versions has no with: block, so nothing
        # can be carried and the caller is the bare template
        assert verify_out == render_caller(TEMPLATE_SOURCES["verify-versions.yml"], "master")

    def test_a_multi_line_value_leaves_the_whole_block_alone(self, tmp_path):
        # A key head carried without its value parses as '' -- silent damage.
        # Anything not single-line means the block is not touched at all.
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        folded = canonical + "      cargo_args: >-\n        --features\n          a b\n      runner: x\n"
        out = self._regen(tmp_path, folded)
        # MUT: carry-key-head-only -- carrying `cargo_args: >-` (and not
        # bailing on the continuation line) reds this.
        assert out == canonical
        # a continuation whose first line is an ordinary `key: value` (the
        # empty-value guard does not apply: the value on the key line is not a
        # fold marker). Caught by the continuation guard, or -- if that one is
        # dropped -- by the non-key-line bail below; see the note after it.
        flow = canonical + "      targets: [a,\n        b]\n      runner: x\n"
        # (For an 8-space continuation the guard above and the `if not m` bail
        # below mask each other -- dropping either alone leaves this green.)
        assert self._regen(tmp_path, flow) == canonical
        # A 6-space continuation is valid YAML too and is NOT caught by the
        # 8-space guard: only `if not m` stands between it and
        # `m.group(1)` raising AttributeError mid-loop.
        # MUT: drop-non-key-bail -- removing the `if not m: return rendered`
        # reds this (with that AttributeError).
        tight = canonical + "      targets: [a,\n      b]\n      runner: x\n"
        assert self._regen(tmp_path, tight) == canonical
        nested = canonical + "      opts:\n        a: 1\n      runner: x\n"
        assert self._regen(tmp_path, nested) == canonical
        empty = canonical + "      opts:\n      runner: x\n"
        # MUT: carry-empty-value -- dropping the `"", "|", ">-"` bail reds this.
        assert self._regen(tmp_path, empty) == canonical

    def test_two_jobs_each_with_a_block_are_left_alone(self, tmp_path):
        # Two jobs' extras would both land in the one-job template's single
        # block -- cross-job contamination. BOTH jobs carry an extra here, so
        # a missing `exactly one with:` guard shows up as the first job's key
        # appearing in the output.
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        with_first_extra = canonical.replace("      devtools-ref: " + PINNED_DEVTOOLS_REF + "\n", "      devtools-ref: " + PINNED_DEVTOOLS_REF + "\n      runner: nightly\n")
        two = with_first_extra + "  other:\n    uses: x/y/z@v1\n    with:\n      other_flag: 1\n"
        out = self._regen(tmp_path, two)
        # MUT: carry-across-jobs -- dropping the `count != 1` guard reds this
        # (runner: nightly lands in the template's job).
        assert out == canonical
        assert ("other_flag" not in out) and ("nightly" not in out)

    def test_a_comment_line_above_a_carried_key_travels_with_it(self, tmp_path):
        # The comment is the reason the input exists; the first cut kept only
        # trailing comments and dropped a standalone one.
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        existing = canonical + "      # hosted lane (#20)\n      runner: x\n"
        out = self._regen(tmp_path, existing)
        # MUT: drop-standalone-comment -- keeping the key but not the line
        # above it reds this.
        assert ("      # hosted lane (#20)\n      runner: x\n") in out, out
        assert out.replace("      # hosted lane (#20)\n      runner: x\n", "") == canonical

    def test_carry_lands_before_secrets_inherit(self, tmp_path):
        # cnb-overflow-lane's block is followed by `secrets: inherit`. A
        # carried key appended after it (or at EOF) yields invalid YAML.
        canonical = render_caller(TEMPLATE_SOURCES["cnb-overflow-lane.yml"], PINNED_DEVTOOLS_REF)
        assert canonical.count("    secrets: inherit") == 1
        existing = canonical.replace("      poll_minutes: 10\n", "      poll_minutes: 10\n      extra_flag: 1\n")
        out = self._regen(tmp_path, existing, "cnb-overflow-lane.yml")
        # MUT: append-at-eof -- inserting after the last line reds this.
        # MUT: append-at-eof -- inserting the carried line after the last
        # line reds this (and yaml.safe_load raises).
        assert ("      poll_minutes: 10\n      extra_flag: 1\n    secrets: inherit\n") in out, out
        yaml.safe_load(out)

    def test_the_cnb_test_really_regenerates_cnb(self, tmp_path):
        # The first cut's helper hardcoded gates=("verify",), so the test
        # above never rewrote cnb and its assertion held on its own input.
        # This proves the rewrite: a templated key is hand-edited in the
        # existing file, and the output must carry the TEMPLATE's value.
        canonical = render_caller(TEMPLATE_SOURCES["cnb-overflow-lane.yml"], PINNED_DEVTOOLS_REF)
        tampered = canonical.replace("      task: cargo-check\n", "      task: hand-edited\n")
        assert tampered != canonical
        out = self._regen(tmp_path, tampered, "cnb-overflow-lane.yml")
        # MUT: wrong-gate-in-helper -- a helper that regenerates some other
        # gate leaves `task: hand-edited` in place and reds this.
        assert (("      task: cargo-check\n") in out) and ("hand-edited" not in out), out

    def test_a_non_utf8_caller_is_left_to_the_template(self, tmp_path):
        # The parent overwrote it without reading. Reading it must not abort
        # the regeneration, and no replaced byte may be written back.
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents = True)
        (wf / "verify-versions.yml").write_bytes((canonical + "      runner: \xff\xfe\n").encode("latin-1"))
        _ensure_workflows(tmp_path, force = True, gates = ("verify",), ref = PINNED_DEVTOOLS_REF)
        out = (wf / "verify-versions.yml").read_text(encoding = "utf-8")
        # MUT: write-replaced-bytes -- dropping the U+FFFD bail reds this.
        assert out == canonical

    def test_a_rustdoc_style_comment_in_the_block_does_not_abort_the_carry(self, tmp_path):
        # A `#:` line is just a comment. The first cut let it fall through to
        # the key matcher and bail on the whole block.
        canonical = render_caller(TEMPLATE_SOURCES["verify-versions.yml"], PINNED_DEVTOOLS_REF)
        existing = canonical + "      #: why this input exists\n      runner: x\n"
        out = self._regen(tmp_path, existing)
        # MUT: bail-on-doc-comment -- treating `#:` as a non-key line reds this.
        assert ("      runner: x\n") in out, out
