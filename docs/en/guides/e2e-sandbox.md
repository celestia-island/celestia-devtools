# Disposable e2e sandboxes

E2E verification drives Chromium constantly, and Chromium drops temp profiles
wherever `TMPDIR` points — usually `/tmp`. When the owning job is killed,
nobody cleans up. `e2e-sandbox` makes the residue impossible by mechanism:
every run gets its own sandbox on the local big disk, removed unconditionally
when the run ends. The 43 GB root-disk incident that forced this facility into
existence is on the [agents-at-scale](../why/agents-at-scale.md) list.

## The residue problem

Workspace-wide verification jobs make heavy use of Playwright/Chromium, and
the browser profile lands in `/tmp`. When a job is killed by `timeout` or
`kill`, or the browser exits abnormally, nobody cleans up — and the residue
accumulates. In the 2026-09-21 root-disk incident, 43 GB of it pushed node-1's
root disk to 97% (a real `ENOSPC`). Chromium and Playwright both respect
`TMPDIR`, so pointing each run's `TMPDIR` at an isolated sandbox and removing
it unconditionally at the end eliminates the residue mechanically instead of
relying on every session remembering to be careful.

## Wrapping a command: `run`

The recommended wiring is one line around any command; cleanup fires on
normal exit, failure, and timeout alike:

```bash
celestia-devtools e2e-sandbox run --label my-e2e -- node script.cjs
celestia-devtools e2e-sandbox run -- pytest -q tests/e2e
```

- `--label` — short label for the sandbox directory name.
- `--keep` — keep the sandbox for debugging instead of removing it (prints
  its path).
- `--timeout SECONDS` — kill the child after SECONDS; `0` (the default) means
  no timeout. A timed-out run exits with `124`, the GNU `timeout` convention.

`run` sets `TMPDIR`, `TMP`, and `TEMP` for the child process, so Chromium's
profile, Playwright's artifacts, and anything allocated through `tempfile`
land inside the sandbox. It also exports the sandbox path as
`E2E_SANDBOX_DIR` for the child. The sandbox root defaults to
`/mnt/work/e2e-sandbox` (the local big disk) and can be overridden with the
`E2E_SANDBOX_ROOT` environment variable; each run gets its own
`<timestamp>-<pid>-<label>` directory under it (the label is sanitized, capped
at 40 characters, and falls back to `run` when omitted). The child is started
in its own process session, so a timeout kill takes down the whole process
tree — grandchildren included — not just the direct child.

## Cleanup semantics

Removal uses `finally` semantics: normal exit, non-zero exit, timeout
(`--timeout`), and SIGTERM/SIGINT all trigger it — unless `--keep`. SIGTERM
and SIGHUP are deliberately converted into exceptions inside the wrapper so
the cleanup path runs; without that, a SIGTERM from CI's `timeout` command
killed the wrapper outright, the cleanup never ran, the sandbox leaked, and
the child became an orphan — exactly the incident this facility exists to
prevent. SIGKILL cannot be caught by anyone, which is why the sweep
subcommands below exist as backstops.

## Backstops: `sweep` and `sweep-tmp`

`sweep` removes stale sandbox directories under the sandbox root — the
backstop for runs whose wrapper was killed outright:

```bash
celestia-devtools e2e-sandbox sweep --max-age 6
```

`--max-age` is the age threshold in **hours** (default 6); `--dry-run` lists
what would be removed without deleting anything.

`sweep-tmp` is the second backstop: it removes orphan Chromium profile
directories from `/tmp` left by jobs that never went through the wrapper:

```bash
celestia-devtools e2e-sandbox sweep-tmp --max-age 60
```

It only touches **directories** that satisfy all of the following: owned by
the current user, named like a Chromium temp directory (at least 20 characters
of `[0-9A-Za-z_-]`), and untouched for longer than `--max-age` **minutes**
(default 60). It never touches files, never touches known system entries
(`systemd-private-*`, `.X11-unix`, `.ICE-unix` and friends), and automatically
skips anything it lacks permission to remove. `--tmp-dir` overrides the
directory swept (default `/tmp`); `--dry-run` lists without deleting.
