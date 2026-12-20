#!/usr/bin/env python3
"""farm-check — shim forwarding to the farm-pollution check in celestia-devtools.

The signature this watches is the one every pnpm farm incident shared
(``_ledger/known-env-issues.md``: easy-hydro-erp 2026-12-04, shittim-chest
2026-12-12, malkuth 2026-12-16, shittim-chest 2026-12-17, shittim-chest 2026-12-19):

    <main>/<repo>/**/node_modules/<package> -> .../_worktree/<repo>/<slug>/...

An install run inside a worktree writes through the worktree link that points at
the main checkout, re-pointing the shared farm at the worktree store; when the
worktree is removed, every gate of every session fails with MODULE_NOT_FOUND.
Each incident was found hours late by a human; nothing watched the shape.

Usage is unchanged: ``python3 _tools/farm_check.py [--repo <name>] [--json]``.
The one implementation lives in celestia-devtools
(``celestia_devtools.lint.farm_check``, also ``celestia-devtools farm-check``).
This path locates the first checkout that actually carries it —
``$CELESTIA_DEVTOOLS_SRC``, then the workspace sibling checkout, then the
checkout this shim sits in — and forwards there, so a copied implementation
cannot drift. It refuses loudly (rc 3) when no checkout has it: a stale main
checkout is a real state and must say so, not report a clean farm.

Report-only by contract: the repair is
``cd <repo> && CI=true pnpm install --frozen-lockfile --prefer-offline`` in the
MAIN checkout, a human/lane decision. This shim never deletes or re-points a link.
"""

from __future__ import annotations
import os
import runpy
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve()
_IMPLEMENTATION = Path("celestia_devtools") / "lint" / "farm_check.py"
#: Workspace layout (``<root>/_tools/farm_check.py``) and checkout layout
#: (``<repo>/_tools/farm_check.py`` or a worktree of it). The existence of the
#: implementation file is the test — a directory that merely exists must not win.
_CANDIDATES = [_SCRIPT.parent.parent / "celestia-devtools" / "src", _SCRIPT.parent.parent / "src"]

def _devtools_src() -> Path | None:
    """The first checkout that actually has ``celestia_devtools/lint/farm_check.py``."""

    explicit = os.environ.get("CELESTIA_DEVTOOLS_SRC")
    candidates = [Path(explicit)] if explicit else []
    candidates.extend(_CANDIDATES)

    for candidate in candidates:
        if (candidate / _IMPLEMENTATION).is_file():
            return candidate

    return None

def main() -> int:
    """Forward to the implementation; rc 3 when no checkout carries it."""

    source = _devtools_src()

    if source is None:
        looked = ", ".join(str(one) for one in _CANDIDATES)
        print(f"[farm-check] forwarding skipped: celestia_devtools/lint/farm_check.py not found in any known layout (looked at {looked}) — fast-forward the celestia-devtools checkout; this shim refuses to run a second implementation, and a missing check must never read as a clean farm", file = sys.stderr)

        return 3

    sys.path.insert(0, str(source))
    argv = [str(source / _IMPLEMENTATION), *sys.argv[1:]]
    sys.argv = argv
    runpy.run_path(argv[0], run_name = "__main__")

    return 0

if __name__ == "__main__":
    raise SystemExit(main())
