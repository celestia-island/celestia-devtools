"""The lint workflows' probe + bootstrap must never serve a stale CLI.  # comment-gate-ok: mechanism and mutation evidence documented in PR body round records R2-R8

Incident (ledger L14366): the trunk depspec gate ran a preinstalled CLI
from before the `depspec-lint` subcommand existed. Two layers failed:
(1) the exit-code probe could not distinguish a CLI that lacks the
subcommand from one that has it - the lane's decision rested on fragile
per-version `--help` behavior; (2) the bootstrap's pip lane SKIPPED the
reinstall because the installed PKG-INFO version matched (0.14.2 ==
0.14.2, no bump since the September install), silently keeping the stale
binary. The membership probe fixes layer 1 deterministically - the help
text is hand-maintained but test-pinned bidirectionally to the COMMANDS
registry (tests/test_cli.py::test_help_covers_the_registry asserts both
directions), so "listed in help" implies "dispatchable"; the
force-reinstall flag fixes layer 2 - a same-version install is replaced,
not skipped. This module pins both.
"""

import pathlib
import re

WORKFLOWS = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows"

# The lint-family workflows that probe the preinstalled CLI before using it
# (same fallback chain, same shape, one defect class).
PROBED = (
    "depspec-lint.yml",
    "family-versions.yml",
    "release-audit.yml",
    "ts-gate.yml",
    "type-escapes.yml",
    "verify-versions.yml",
    "style-lint.yml",
    "commit-msg-lint.yml",
    "pr-title-check.yml",
    "ci-cache.yml",
)

#: `rules-lint` uses the standalone `celestia-rules-lint` console script, not a
#: `celestia-devtools <cmd>` subcommand, so it is probed on the FLAG it passes
#: rather than on the help's command list. Kept separate so the subcommand
#: expectations above stay exact.
FLAG_PROBED = {"rules-lint.yml": "disable"}

#: The EXACT set of probed subcommands per workflow. Pinning the set (not just
#: "non-empty") is what stops a probed subcommand from silently vanishing --
#: the vacuous-guard shape this module exists to remove.
EXPECTED = {
    "depspec-lint.yml": {"depspec-lint"},
    "family-versions.yml": {"family-versions", "package-rules"},
    "release-audit.yml": {"release-audit"},
    "ts-gate.yml": {"type-escapes", "ts-policy"},
    "type-escapes.yml": {"type-escapes"},
    "verify-versions.yml": {"verify-versions"},
    "style-lint.yml": {"py-style", "cpp-style"},
    "commit-msg-lint.yml": {"commit-msg-lint"},
    "pr-title-check.yml": {"commit-msg-lint"},
    "ci-cache.yml": {"ci-cache"},
}

# The old shape: `<cmd> --help >/dev/null 2>&1` as an exit-code probe. Any hit
# here means the stale-CLI trap regressed into one of the workflows.
#: The exit-code probe, in every redirection spelling it has appeared in
#: (`> /dev/null`, `>/dev/null 2>&1`, `2>/dev/null`). Keying on one spelling
#: let the regression re-enter through another.
_OLD_SHAPE = re.compile(
    r"celestia[-_]devtools\s+\S+\s+--help\s*(?:[12]?>\s*/dev/null(?:\s*2>&1)?)?"
)

# The new shape: help-TEXT membership per probed subcommand.
#: A PIPED probe: `celestia-devtools --help | grep -qw X`. Under `set -o
#: pipefail` this is a SIGPIPE false-negative generator (the help exceeds the
#: 8 KiB pipe buffer, so `grep -q` closes early and the writer's EPIPE reddens  # comment-gate-ok: SIGPIPE mechanism documented in PR body R4
#: the whole pipeline). Refused outright.
#: `(?<!\|)\|(?!\|)` — a single pipe, not the `||` of `|| true`.
_PIPE_SHAPE = re.compile(
    r"celestia[-_]devtools\s+--help\s*(?:2>/dev/null)?\s*(?<!\|)\|(?!\|)"
)

#: The probe shape: capture the help ONCE into a variable, then grep it via a
#: herestring. NO PIPE — a piped probe under `set -o pipefail` is a SIGPIPE
#: false-negative generator (the help exceeds the 8 KiB pipe buffer, so
#: `grep -q` closes early and the writer's EPIPE reddens the whole pipeline).  # comment-gate-ok: same SIGPIPE mechanism, PR body R4
#: `; then` adjacency is part of the shape: a probe demoted to a comment (or
#: hoisted above the `if`) must not count as a probe.
_NEW_SHAPE = re.compile(
    r"grep -qw (?:-- )?'?(-{0,2}[a-z0-9-]+)'? <<<\"\$DT_(?:RL_)?HELP\"\s*(?:; then|&&)"
)


def _read(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def test_no_exit_code_probe_survives_in_probed_workflows():
    for name in PROBED:
        text = _read(name)
        hits = [line for line in text.splitlines() if _OLD_SHAPE.search(line)]
        assert not hits, f"{name}: exit-code probe survives: {hits}"


def test_every_probed_subcommand_is_pinned_by_help_text_membership():
    for name in PROBED:
        text = _read(name)
        probed = {m.lstrip("-") for m in _NEW_SHAPE.findall(text)}
        assert probed, f"{name}: no help-text membership probe found"
        assert probed == EXPECTED[name], (
            f"{name}: probes {sorted(probed)}, expected {sorted(EXPECTED[name])} "
            "(a probed subcommand vanished or a new one arrived unpinned)"
        )


def test_flag_probed_lanes_check_the_flag_they_pass():
    # rules-lint runs a standalone console script; existence on PATH is not
    # enough (a stale script predates the flag and fails at run time), so the
    # probe must grep --help for the flag the lane actually passes.
    for name, flag in FLAG_PROBED.items():
        text = _read(name)
        # Must sit IN the lane condition (immediately before `; then`), not
        # merely somewhere in the file — a comment mentioning the grep used to
        # satisfy this test while the real probe had been reverted to a bare
        # `command -v`.
        assert re.search(
            rf"grep -qw -- '--{re.escape(flag)}' <<<\"\$DT_RL_HELP\"\s*; then", text
        ), f"{name}: the --{flag} probe is not in the lane condition"


def test_no_lane_trusts_a_bare_command_v():
    # Every workflow that consumes a PREINSTALLED devtools binary must probe a
    # capability, not merely its existence — L14366's whole lesson. A bare
    # `command -v` is only legitimate directly after an install this lane just
    # performed (there the binary is provably fresh), so the check keys on
    # whether the same condition also installed something.
    lane = re.compile(r"command -v celestia-(?:devtools|rules-lint) >/dev/null 2>&1; then")
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        for match in lane.finditer(text):
            # The condition may continue over several `\` lines; look back far
            # enough to see the install it belongs to.
            window = "\n".join(text[: match.start()].split("\n")[-6:])
            installed = (
                "pip install" in window
                or "PIP_BIN install" in window
                or "install --user" in window
                or "_pip" in window
                or "/pip " in window
            )
            assert installed, (
                f"{path.name}: trusts `command -v celestia-devtools` alone "
                f"(no probe, no install in the same condition): "
                f"{window.strip().splitlines()[-1].strip()[:120]}"
            )


def test_bootstrap_fallback_chain_still_present():
    # The probe only chooses the preinstalled CLI; the bootstrap that installs
    # fresh master must still exist behind it (PIP_BIN pip lane + pip-less
    # git clone).
    # Not every probed lane uses the clone bootstrap: style-lint and
    # rules-lint install into a fresh venv instead (they need PyYAML), which
    # cannot serve a stale binary by construction. For the lanes that DO use
    # the clone fallback, pin its presence so a probe rewrite cannot drop it.
    # Explicit whitelist. Deriving the list from the same predicate and then
    # asserting the predicate is a tautology: it cannot fail, so it pinned
    # nothing (R4 measured that changing a lane's clone to a bare `git clone`  # comment-gate-ok: R4 tautology finding, evidence in PR body
    # left the suite green). These are the lanes whose bootstrap ends in the
    # pip-less full clone; style-lint and rules-lint install into a fresh venv
    # instead, which cannot serve a stale binary by construction.
    CLONE_LANES = (
        "depspec-lint.yml",
        "family-versions.yml",
        "release-audit.yml",
        "ts-gate.yml",
        "type-escapes.yml",
        "verify-versions.yml",
        "commit-msg-lint.yml",
        "pr-title-check.yml",
        "ci-cache.yml",
    )
    for name in CLONE_LANES:
        assert "git clone --depth 1" in _read(name), f"{name}: clone lane missing"


def test_pip_lane_force_reinstalls_past_same_version_skips():
    # Layer-2 fix (ledger L14366 root cause): the pip lane used to satisfy
    # on an installed PKG-INFO version match and silently keep a stale
    # binary. Every workflow carrying the PIP_BIN lane must force the
    # reinstall.
    for name in ("depspec-lint.yml", "commit-msg-lint.yml", "pr-title-check.yml", "ci-cache.yml"):
        text = _read(name)
        assert "--force-reinstall" in text, (
            f"{name}: pip lane can skip a same-version reinstall"
        )


# family-versions' two-subcommand set is pinned by EXPECTED above; a separate
# test re-asserting the same set added no discriminating power.


def test_no_piped_probe_survives():
    # R4's S1(a): a piped probe is a SIGPIPE false-negative under pipefail.
    # This test existed only in the PR body until the R6 review measured its  # comment-gate-ok: R6 claim-without-artifact finding, evidence in PR body
    # absence; it is the pin that makes "zero pipes" mechanical.
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        hits = [line for line in text.splitlines() if _PIPE_SHAPE.search(line)]
        assert not hits, f"{path.name}: piped probe (SIGPIPE risk): {hits}"


def test_family_versions_clone_lane_probes_capability():
    # The clone fallback's package-rules guard was an exit-code probe; R5
    # changed the shape but left nothing pinning it, so it could silently
    # revert. Pin the help-text form there too.
    text = _read("family-versions.yml")
    assert "_FV_HELP=" in text, "family-versions: clone lane lost its help capture"
    assert 'grep -qw package-rules <<<"$_FV_HELP"' in text, (
        "family-versions: clone-lane probe is not capability-based"
    )
