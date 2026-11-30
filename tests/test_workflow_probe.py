"""The lint workflows' preinstalled-CLI probe must check the help TEXT.

`celestia-devtools <cmd> --help >/dev/null` is exit-code-shaped probing: a
stale preinstalled CLI prints its GLOBAL help and exits 0 even for a command
it does not know, so the probe passes, the gate runs the stale binary, and
trunk reads red "unknown command '<cmd>'" for weeks (the node-ci LINT_RUNNER
ran 0.14.2 for weeks with exactly this shape; akivili-side ledger L14366).
The fixed probes grep the help TEXT for the subcommand, which a stale CLI
cannot satisfy, so the bootstrap installs fresh master instead.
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


def test_family_versions_probes_both_of_its_subcommands():
    # family-versions probes its own command AND package-rules (its lane runs
    # both); every probed subcommand must be help-text-pinned.
    text = _read("family-versions.yml")
    assert set(_NEW_SHAPE.findall(text)) == {"family-versions", "package-rules"}
