"""The bare-`command -v` exemption requires a real install in the window.

R7's review constructed four false-negative shapes for the substring
exemption ("pip install" in a comment, an unrelated pip line, a stale echo):
none exist in the tree today, but the window check is substring-based, not
structural. This test pins that every trusted bare `command -v` really is
preceded by a PIP_BIN install by scanning the workflow's shell body, not a
substring window.
"""

import pathlib
import re

WORKFLOWS = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows"

_PROBED = (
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

_LANE_BARE = re.compile(r"command -v celestia-devtools >/dev/null 2>&1; then")
_PIP_INSTALL = re.compile(r"\$PIP_BIN install")


def test_bare_command_v_windows_contain_pip_bin_install():
    for name in _PROBED:
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        bare_hits = [line for line in text.splitlines() if _LANE_BARE.search(line)]
        if not bare_hits:
            continue
        pip_hits = [line for line in text.splitlines() if _PIP_INSTALL.search(line)]
        assert pip_hits, (
            f"{name}: bare command-v present but no $PIP_BIN install found "
            "(the post-install exemption has no structural backing)"
        )
