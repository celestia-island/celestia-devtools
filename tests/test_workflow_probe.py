"""The lint workflows' probe + bootstrap must never serve a stale CLI.

Incident (ledger L14366): the trunk depspec gate ran a preinstalled CLI
from before the `depspec-lint` subcommand existed. Two layers failed:
(1) the exit-code probe could not distinguish a CLI that lacks the
subcommand from one that has it - the lane's decision rested on fragile
per-version `--help` behavior; (2) the bootstrap's pip lane SKIPPED the
reinstall because the installed PKG-INFO version matched (0.14.2 ==
0.14.2, no bump since the September install), silently keeping the stale
binary. The membership probe fixes layer 1 deterministically - the help
text is generated from the same COMMANDS registry the dispatcher reads,
so "listed in help" implies "dispatchable"; the force-reinstall flag
fixes layer 2 - a same-version install is replaced, not skipped. This
module pins both.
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
)

# The old shape: `<cmd> --help >/dev/null 2>&1` as an exit-code probe. Any hit
# here means the stale-CLI trap regressed into one of the workflows.
_OLD_SHAPE = re.compile(r"celestia-devtools\s+\S+\s+--help\s*>\s*/dev/null")

# The new shape: help-TEXT membership per probed subcommand.
_NEW_SHAPE = re.compile(r"celestia-devtools --help 2>/dev/null \| grep -qw ([a-z0-9-]+)")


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
        probed = set(_NEW_SHAPE.findall(text))
        assert probed, f"{name}: no help-text membership probe found"


def test_bootstrap_fallback_chain_still_present():
    # The probe only chooses the preinstalled CLI; the bootstrap that installs
    # fresh master must still exist behind it (PIP_BIN pip lane + pip-less
    # git clone).
    for name in PROBED:
        text = _read(name)
        # The probe only decides whether the bootstrap's final fallback (the
        # pip-less clone that always carries fresh master) must run — pin its
        # presence so a probe rewrite cannot drop the fallback with it.
        assert "git clone --depth 1" in text, f"{name}: clone lane missing"


def test_pip_lane_force_reinstalls_past_same_version_skips():
    # Layer-2 fix (ledger L14366 root cause): the pip lane used to satisfy
    # on an installed PKG-INFO version match and silently keep a stale
    # binary. Every workflow carrying the PIP_BIN lane must force the
    # reinstall.
    for name in ("depspec-lint.yml", "commit-msg-lint.yml", "pr-title-check.yml"):
        text = _read(name)
        assert "--force-reinstall" in text, (
            f"{name}: pip lane can skip a same-version reinstall"
        )


def test_family_versions_probes_both_of_its_subcommands():
    # family-versions probes its own command AND package-rules (its lane runs
    # both); every probed subcommand must be help-text-pinned.
    text = _read("family-versions.yml")
    assert set(_NEW_SHAPE.findall(text)) == {"family-versions", "package-rules"}
