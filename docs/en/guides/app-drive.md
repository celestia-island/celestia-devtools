# Driving a desktop debug build

Desktop verification used to mean hand-rolled CDP plumbing per session, and
the cleanup half of it was where processes leaked and pids got killed on
faith. `app-drive` standardizes the channel — the "process ownership doubt"
entry on the [agents-at-scale](../why/agents-at-scale.md) list is exactly
the failure its close path refuses to repeat.

The desktop debug loop used to be hand-written CDP scripts per investigation:
launch the Tauri debug binary with `--remote-debugging-port`, poll
`/json/list`, evaluate JavaScript, capture screenshots, click through
settings, record the boot-chrome lifecycle, and hope the window and its child
processes got closed. `app-drive` standardizes that channel: one command
group, one JSON protocol, and a close path that only ever touches a process it
launched and can prove it launched. `close` and `--replace` are the only
user-facing subcommands that terminate a process; `launch` failure cleanup may
also terminate the child it just spawned, but only through the identity it
recorded - never an already-exited child, never a bare pid.

The CDP port comes from the [ports](./ports.md) facility, so a debug shell
never collides with another app's:

```console
$ celestia-devtools app-drive launch target/debug/shittim_chest_tauri
{"ok": true, "protocol": 2, "cmd": "launch", "app": "exe-3f9a1c7d2e4b", "pid": 41992, "cdp_port": 9222, "page": {"id": "CC44...", "url": "http://localhost:5173/"}, ...}
```

`launch` sets `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=<cdp port>` (pre-existing flags are preserved), waits for its target page, records the process identity, and writes a per-app state file under `%LOCALAPPDATA%/celestia/app-drive` (the XDG twin on POSIX). the app key is `--app` when given, otherwise a hash of the resolved executable path, so two same-stem executables never share a state file. Extra app arguments are passed after a bare `--` separator (for example `app-drive launch my_app -- --window second`); without it an unknown argument is a usage error.

Scope: **CDP only.** `app-drive` allocates and claims the CDP port; it does
not allocate a vite port and does not start or verify the frontend server. A
compiled debug build keeps the `devUrl` baked in at build time, so exporting a
vite port it never reads would only pretend to prevent cross-wiring. Serve the
frontend with `vite-serve`/[`ports`](./ports.md) and point the build at it at
build time. `--env` refuses to override `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`
/ `CELESTIA_CDP_PORT` (app-drive derives those from the allocated port).

## Safe close: the identity contract

`close` and `--replace` are the only user-facing subcommands that terminate a
process at the operator's request, and they have to justify it. `launch`
records the resolved full executable path, the process creation token (Windows
`GetProcessTimes` FILETIME, Linux `/proc/<pid>` starttime) and the token kind.
Both are re-read and compared before the graceful signal and AGAIN after the
graceful attempt times out, immediately before any forced signal. When any
piece is missing, unreadable or different, the command **fails closed**: exit
1, state file and port claim kept, and no signal sent to the process. A state
file from an older schema is refused as `state-outdated`; recover that wedged
handle with `close --app <key> --discard-state` or
`close --state-file <path> --discard-state` (drops the state and CDP claim
without touching the process - close the old process manually), and pass
`--discard-state` to `launch` instead of refusing to start. Discarding a
CURRENT-schema handle additionally needs `--force`, because it records a live
identity. When the recorded pid cannot be confirmed alive (exit status
unavailable AND identity unreadable, e.g. access-denied), `close` fails
closed, keeps the state, and reports the probe reason (access-denied vs
no-such-process); `--force` is the explicit unverified break-glass - it kills
the recorded pid without verification, or drops an unconfirmable state without
touching it; `--pid N --force` signals that pid directly (through its process
group when it leads one, otherwise the pid itself), so it also works for
processes that are not group leaders. An app that exited normally also leaves
its state behind: `close` reports `process-unconfirmed` and needs `--force`
before the handle is removed. The Windows recorded path comes from Python's
`resolve()` while the live path comes from `QueryFullProcessImageNameW`, so a
symlinked or 8.3-short launch path can differ textually: comparison also tries
`realpath` and still fails closed when equality cannot be proven (relaunch
through the canonical path). Platforms without `/proc` (macOS) cannot expose
the identity, so `close`/`--replace` fail closed there. `--replace` also
refuses when the recorded executable differs from the one being launched
(`replace-exe-mismatch`).

A launch state file (schema 2) looks like this:

```json
{"schema": 2, "protocol": 2, "app": "exe-3f9a1c7d2e4b", "pid": 41992, "exe": "C:/work/chest/target/debug/shittim_chest_tauri.exe", "create_token": "133670000000000000", "create_kind": "windows-filetime", "cdp_port": 9222, "cwd": "C:/work/chest", "launched_at": "2026-10-28T15:00:00Z", "log_dir": "...", "command": ["..."]}
```

Launch hygiene: `--env` and an explicit `--log-dir` are validated before a
port is acquired, so a bad value cannot leak a CLI-owned claim (the
timestamped default log directory is created only after the port is acquired).
If writing the state or the port claim fails, `launch` terminates the child it
just spawned through its recorded identity; if the child had already exited it
sends no kill at all, and if no identity was ever recorded it refuses to
blind-kill a bare pid (a reused pid could belong to anything) - it keeps a
closable state file and reports the pid instead. A direct Popen child is
observed through `wait()`/`poll()` rather than pid liveness, so a POSIX zombie
is reaped instead of being mistaken for a running process. Ctrl+C before the
spawn leaves nothing to clean; after it, the same cleanup path runs, prints
the envelope and exits 130.

## Protocol

Every subcommand prints exactly one ASCII JSON object to stdout and exits `0`
on success, `1` on a runtime failure, or `2` on a usage error; progress and
diagnostics go to stderr, so `| jq` stays clean. Envelopes use `ensure_ascii`,
so a gbk/cp936 stdout cannot crash on out-of-codepage page text:

```json
{"ok": true, "protocol": 2, "cmd": "status", "port": 9222, "target": {"id": "...", "url": "..."}, "state": {"boot_chrome": "claimed", "has_bar": false, "tauri": true}}
{"ok": false, "protocol": 2, "cmd": "wait", "error": {"code": "timeout", "message": "condition not satisfied within 10s"}}
```

`protocol` is the envelope version and `error.code` is the stable discriminant
(`cdp-unreachable`, `cdp-protocol`, `js-exception`, `selector-not-found`,
`identity-unavailable`, `pid-mismatch`, `timeout`, ...). `--pretty` indents
the envelope for humans; `--raw` (eval only) prints the bare ASCII JSON value
instead of the envelope. The `state` object behind `status` / `wait` / `watch`
is the desktop debug contract: `boot_chrome` (the `data-hk-boot-chrome`
attribute: `active` / `claimed` / absent), `has_bar` / `bar_driver` (the
`#hk-boot-chrome` element), `degraded`, `ready_state`, `title`, `url`,
`tauri` (whether `window.__TAURI__.core.invoke` exists), `body_text_head`, and
friends.

| Command | What it does |
| --- | --- |
| `app-drive targets` | list the `/json/list` targets even when no page target exists (`--prefer-url` / `--target` select one) |
| `app-drive status` | selected target + boot-chrome/page state |
| `app-drive eval "JS"` | evaluate JS (promises awaited, result by value); `--raw` prints the bare value, `--out FILE` saves it |
| `app-drive shot out.png` | capture a PNG/JPEG screenshot |
| `app-drive click "CSS"` | click a selector (`element.click()`, or `--mouse` for real mouse events at the element center) |
| `app-drive wait --selector/--expr/--boot-chrome` | poll until a condition matches; `--timeout` is the condition deadline, `--shot FILE` captures on match |
| `app-drive watch --out DIR` | record state transitions and screenshots; `--reload` captures a fresh boot-chrome lifecycle |
| `app-drive launch <exe>` | allocate the CDP port, launch with the CDP environment, wait for the page |
| `app-drive close` | identity-verified graceful then forced close of the launched pid only; `--force` = explicit unverified break-glass, `--discard-state` drops a stale/outdated handle (a current-schema handle needs `--force` too) |

## Typical desktop verification loop

```console
$ celestia-devtools app-drive launch packages/app/tauri/target/debug/shittim_chest_tauri --app shittim-chest
$ celestia-devtools app-drive watch --app shittim-chest --reload --out _scratch/boot --stop-boot-chrome claimed
$ celestia-devtools app-drive shot --app shittim-chest _scratch/boot/final.png
$ celestia-devtools app-drive eval --app shittim-chest --out _scratch/report.json "window.__TAURI__.core.invoke('local_suite_report')"
$ celestia-devtools app-drive close --app shittim-chest
```

`watch` writes `timeline.jsonl` (one JSON sample per line), `watch.json`
(transitions, screenshots, final state, stop reason) and `shot-NN-<ms>.png` on
every change. It stops early with `--stop-boot-chrome claimed` or
`--stop-selector CSS`, otherwise when `--duration` elapses.

## Attaching to a running app

`--port` attaches to any CDP endpoint directly (no launch state needed).
Attach commands never allocate or claim a port, and `--app` without a launch
state fails with `no-launch-state` instead of inventing one. `--prefer-url`
picks between several page targets and `--target ID` pins an exact target on
every attach command (status/eval/shot/click/wait/watch). `--timeout` bounds
connect/response waits (and is the condition deadline for `wait`).

That is also the documented path outside Windows: WebView2 exposes CDP, but
WebKitGTK on Linux and WKWebView on macOS do not, so serve the built webui
(`vite-serve`) and drive it in a Chromium/Edge started with
`--remote-debugging-port=N`. The client itself is stdlib-only (a minimal RFC
6455 implementation in `env/cdp.py` that validates server frames instead of
trusting them, and refuses `wss://` rather than pretending to own a TLS trust
policy): the channel needs text frames over loopback, so no new runtime
dependency is added to a package consumed by the whole fleet, and the subset
is pinned by unit tests plus a fake CDP endpoint. A second instance of the
same WebView2 app needs `--env WEBVIEW2_USER_DATA_FOLDER=<dir>`; sharing the
running instance's profile makes WebView2 fail to create the webview
(`0x8007139F`).
