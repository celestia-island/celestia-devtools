#!/usr/bin/env python3
"""Shim: the same-day release-age pin check lives in celestia-devtools.

The rule (ledger L14394): every ``@celestia-island/*`` version a repository's
``pnpm-lock.yaml`` resolves that was published inside ``minimumReleaseAge``
must appear verbatim (``"@celestia-island/<name>@<version>"``) in
``pnpm-workspace.yaml``'s ``minimumReleaseAgeExclude``. Without the exact pin
pnpm's supply-chain gate refuses the WHOLE install
(``ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION``) and nothing on the trunk rolls —
which is what happened three times on 2026-11-17 and again on 2026-12-04, when
three chest commits piled onto a lockfile that was already known-red.

The implementation is ``celestia_devtools.lint.same_day_pins`` (one copy: the
``celestia-devtools same-day-pins`` command, the ``pr-merge-gate`` lockfile gate,
and chest's ``same-day-pin-lint`` workflow shim all drive it). This path
forwards to the checkout copy, same shape as ``dep_advisory_scan.py`` and
``domain_leak_scan.py``, so the checkout version is what runs and no second
implementation can drift here.

Adoption is per repository and deliberate: a tree without
``pnpm-workspace.yaml`` has no release-age gate, so nothing can violate it. This
shim stays silent (rc 0) there rather than red every run of a repository that
never opted in; ``celestia-devtools same-day-pins --root <tree>`` reports the
same thing to a caller who asks directly.

Exit codes forward verbatim: 0 clean, 1 missing pin, 2 usage / unreadable
workspace file, 3 the check could not run. rc 3 is ambiguous on purpose and
always fail-closed: it is what the shim exits when the implementation is
missing (a stale main checkout is a real state and must say so), and also
what the implementation exits when the registry cannot answer or a version
has no publish time (since devtools #356). Read the ``FAIL:`` line to tell
them apart — the shim's names the path, the implementation's names the packages.
"""
import importlib.util
import json
import os
import runpy
import sys
from urllib.parse import unquote

# `CELESTIA_SAME_DAY_PINS_IMPL` points at a worktree copy while the devtools PR
# is open (same seam as chest's workflow shim); unset, it is the main checkout.
IMPLEMENTATION = os.environ.get("CELESTIA_SAME_DAY_PINS_IMPL") or "/mnt/codespace/celestia-devtools/src/celestia_devtools/lint/same_day_pins.py"

sys.argv[0] = "same-day-pins"

if not os.path.exists(IMPLEMENTATION):
    print(f"FAIL: the same-day-pin implementation is missing at {IMPLEMENTATION} — " "fast-forward the celestia-devtools checkout (the rule lives there since 2026-12-04, L14394)", file = sys.stderr)
    raise SystemExit(3)

# The tree to judge: `--root <path>`, or the first positional argument (the
# `same-day-pins <path>` shape the pre-shim chest script had), or the cwd. Both
# spellings reach the devtools CLI, which accepts them identically.
if "--root" not in sys.argv:
    positional = [arg for arg in sys.argv[1:] if arg and not arg.startswith("-")]
    root = positional[0] if positional else os.getcwd()

    if not os.path.isfile(os.path.join(root, "pnpm-workspace.yaml")):
        # No release-age gate in this tree → nothing to pin. Loud, not silent.
        print(f"⏭️  same-day-pins: no pnpm-workspace.yaml under {root} — no release-age gate, nothing to pin")
        raise SystemExit(0)

# Offline registry seam (canaries, air-gapped lanes): a JSON file mapping
# `<package>` -> `{<version>: <publish time>}` answers the registry instead of
# the network. Set by tests, never by the workflow.
fixture = os.environ.get("CELESTIA_SAME_DAY_PINS_REGISTRY_FIXTURE")

if fixture:
    with open(fixture, "r", encoding = "utf-8") as handle:
        table = json.load(handle)

    def _offline(url: str) -> dict:
        return {"time": table.get(unquote(url.rsplit("/", 1)[-1]), {})}

    _spec = importlib.util.spec_from_file_location("_same_day_pins_offline", IMPLEMENTATION)
    _impl = importlib.util.module_from_spec(_spec)
    sys.modules["_same_day_pins_offline"] = _impl
    _spec.loader.exec_module(_impl)
    _impl._fetch_json = _offline
    raise SystemExit(_impl.main(sys.argv[1:]))

runpy.run_path(IMPLEMENTATION, run_name = "__main__")
