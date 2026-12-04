# The domain leak gate

A strategy of "one generic host, many vertical instances" degrades in small
steps: industry vocabulary seeps into the host core until a second domain can
no longer be plugged in. A rule nobody can run is a suggestion, so
`celestia-devtools domain-leak` makes the criterion executable (the same
failure shape is listed, among the fleet's concurrency incidents, in
[why agents at scale need mechanical discipline](../why/agents-at-scale.md)).
It scans the host-core repositories listed in `SCOPE` (whole repository;
`domain_*` packages are the legitimate domain zone) for the industry terms
listed in `TERMS`, and exits non-zero on any hit that the baseline does not
cover.

```bash
celestia-devtools domain-leak                  # full scan (human or weekly sweep)
celestia-devtools domain-leak --staged         # pre-commit: this repo's staged content
celestia-devtools domain-leak --pushed         # pre-push: ref lines on stdin
celestia-devtools domain-leak --pushed-range B H # CI: the diff of B..H
celestia-devtools domain-leak --json           # machine-readable
celestia-devtools domain-leak --selftest       # 34 assertions: patterns, hooks, prune
```

- **Reach** — each repository in `SCOPE` is scanned in full (any tracked-file
  extension in `EXTS`, and the file *name* counts too, since
  `hydrogen_flow.rs` leaks just as loudly as its contents). The empty include
  prefix means "whole repository", so nothing hides in `res/`, `scripts/`,
  `examples/`, `benches/` or `tests/`.
- **Word list** — CJK terms match literally, ASCII terms match
  case-insensitively, and the localized forms are listed so a translated
  document cannot carry the word that the English one may not. Adding a term
  means editing `TERMS` **and** the matching self-test positive, in the same
  pull request.
- **Baseline** —
  `src/celestia_devtools/lint/domain_leak_baseline.json` ships inside the
  package and records the tracked debt. **Baseline changes are pull requests
  against this repository**: the review is the gate, and no consumer can edit
  a local copy and expect it to hold. A fix PR runs `--prune-baseline` in the
  same batch so a repaired entry never lingers.
- **Fail-closed** — hook mode refuses (`rc 2`) when the repository cannot be
  identified by path or by a family `origin`, instead of silently passing; a
  violation is always printed to stderr even under `--quiet`, and so is every
  warning (a missing repository, a refusal reason): `--quiet` silences the
  *report* body and the summary line, never the fact that the scan could not
  see everything it claims to cover. The full scan refuses (`rc 2`) too when
  **no root was declared and no workspace markers were found** (an installed
  wheel, a checkout outside the workspace): scanning anyway would report a
  green pass over zero reachable repositories. Declaring the root with
  `--workspace` / `$CELESTIA_WORKSPACE` opts out — the caller then owns a
  wrong root, and missing repositories stay warnings. `--prune-baseline`
  refuses (`rc 2`) in the same way when **any scanned repository is missing
  under the resolved root**: the missing repositories' entries would look
  stale and be deleted from a committed file, so the refusal leaves it
  byte-for-byte untouched. Exit codes: `0` clean or baseline-only, `1` a hit
  outside the baseline, `2` configuration, usage or git error.

The workspace is located from the checkout layout (the nearest ancestor
holding `_tools/claim.py` plus `_ledger/`), overridable with `--workspace` or
`$CELESTIA_WORKSPACE`; the baseline likewise via `--baseline` or
`$CELESTIA_DOMAIN_LEAK_BASELINE`. The self-test builds a throwaway workspace
and a real git repository, so it needs neither network nor the workspace
itself.
