# Fleet judgement

`judge-fleet` is the read-only half of fleet operations: it samples a malkuth
fleet through its MCP read tools and reports mechanical verdicts with the
evidence behind each one, and it never acts — the one executor subcommand
acts only on an externally approved handoff bundle (the command surface is in
the [CLI reference](../reference/cli.md)).

`celestia-devtools judge-fleet` samples a malkuth fleet through its **MCP read tools**
(`malkuth_status`, `malkuth_logs`, `malkuth_probe`) over a few ticks and reports
mechanical verdicts with the evidence behind each one.

**What it can see.** A malkuth server's run registry is *in process*: it holds the runs
that server itself started, and there is no attach mechanism. An external client
therefore **cannot observe a fleet somebody else holds** — not a limitation of this tool
but of the transport. So `judge-fleet` offers a **bring-your-own-fleet** demo path
(`--supervise`) and otherwise reports `no fleet`. A platform-side judge that must watch a
running fleet has to own the MCP session itself (that embedding is the follow-up slice).

```bash
celestia-devtools judge-fleet                                   # judge a session it spawns (usually: no fleet)
celestia-devtools judge-fleet --supervise "sleep 600"           # DEMO: supervise a command, judge that fleet
celestia-devtools judge-fleet --supervise "my-service --port 3005" --probe-url http://127.0.0.1:3005
celestia-devtools judge-fleet --ticks 5 --interval 30 --json    # longer window, machine-readable
celestia-devtools judge-fleet --mcp-cmd "malkuth mcp"           # explicit server command (shlex-split)
```

**The executor (`judge-fleet act`)** is the only path that acts, and it needs a handoff
bundle — scepter's `Export` output for one *approved* proposal — on **stdin** (never
argv: the gate token is an execution right). It registers the gate approval
(`malkuth_approve`), performs exactly one `malkuth_restart`/`malkuth_drain`, and prints one
JSON result. It holds **no scepter credential** and writes no state: the durable audit row
is scepter's, written back by the platform session.

```bash
celestia-devtools judge-fleet act --handoff bundle.json --dry-run   # preflight only
celestia-devtools judge-fleet act < approved-handoff.json --json     # one approved action
celestia-devtools judge-fleet act --supervise "sleep 600" < handoff # DEMO: bring a fleet, act on it
```

`--supervise` is a **demo path, not a production action surface**: malkuth's run registry is
in-process, so a CLI can only act on a fleet *it* supervises. The switch starts one through the
server, binds the handoff's target identity (`run_id`/`worker_id`/`pid`/`starttime`) to that
run, acts, and then drains it — the same lifecycle the judge's `--supervise` uses, because
both share `demo_fleet.supervision`. Production runs on the platform's own supervising
session (`act.run_act(bundle, session)`), never through this switch. The handoff still
authorises the action: `--supervise` supplies the target, not the approval.

Its tool allowlist is separate and disjoint from the judge's (`ACTION_TOOLS` =
`status`/`approve`/`restart`/`drain`): the judgement session cannot reach a mutating tool,
and the executor cannot read logs or probes. Preflight refusals carry stable codes —
`bundle_invalid`, `action_not_supported`, `action_not_justified`, `window_expired`,
`target_unknown`/`target_gone`, `identity_missing`, `target_changed` — and gate refusals
pass malkuth's own codes through (`approval_required` / `expired` / `consumed` /
`blocked`) with the operator's next move in `hint`. Exit codes: `0` executed, `2` usage,
`3` refused, `4` execution failed, `5` malkuth unavailable.

`--supervise` is a **demo path, not an action surface**: it is the only place the package
sends `malkuth_supervise` (isolated in `judge/demo_fleet.py`), it always drains at the end
(`--supervise-timeout`, default `max(10s, ticks×interval + 8s)`), and it sweeps the
processes it spawned.

| Code | Mechanical condition | Source |
| --- | --- | --- |
| A1 | readiness non-2xx/3xx for N ticks while running | `malkuth_probe` |
| A2 | identical log tail for N ticks while uptime rises (after a warm-up floor) | `malkuth_logs` |
| B1 | `restart_count` delta inside the window **or** a saturated rate (catches a loop that filled before the window opened) | `malkuth_status` |
| B2 | `running -> restarting` transitions inside the window | `malkuth_status` |
| B3 | run draining for N ticks with a worker still running | `malkuth_status` |
| C1 | readiness down + long uptime + frozen log tail (all three) | `probe` + `logs` |
| C2 | `last_error` set while the worker has **never** reached `running` inside the window (never came up) | `malkuth_status` |

A3 (no-progress) is reserved: it needs a platform-provided progress endpoint.

**Status — a finding is never "ok", and "not evaluated" is never "healthy".**

| status | meaning | text output |
| --- | --- | --- |
| `ok` | every applicable predicate was evaluated and nothing fired (an empty registry is `ok` too) | `结论: 健康` |
| `indeterminate` | nothing fired, but at least one predicate could not be evaluated (no `--probe-url`, unreadable logs, a probe that never answered) | `结论: 未判定` + the list |
| `failed` | at least one predicate fired (severity per verdict: `critical` / `suspicious`) | `结论: 失败` + the verdicts |
| `unavailable` | nothing could be read at all (transport, non-JSON framing, missing capability) — no judgement exists | `无法判定: <reason>` |

The order is `failed` > `indeterminate` > `ok`: a consumer that gates on `status == "ok"`
will never act on a fleet that has a finding, and will never treat a half-observed fleet
as healthy. A probe that *answered* non-2xx is a readiness signal; a probe that never
answered goes to `indeterminate` instead of producing an A1 verdict. Exit status is `0`
for any report (including "no fleet" and "cannot judge") and `2` for usage errors.

**Suggested actions (advisory only).** Every report also carries `suggested_actions`:
`{run_id, worker_id, action, confidence, reason, evidence}`, where `action` is one of
`observe` / `notify` / `restart` / `drain`. There is exactly **one action per target**,
chosen by this fixed priority (two contradicting actions for one worker would be worse than
none) — `fleet` produces verdicts only, `judge/advice.py` is the single suggestion source:

| Priority | Trigger | Suggestion | Why |
| --- | --- | --- | --- |
| 1 | `C2` (`last_error` set and the worker never came up in the window) | `notify` | a spawn failure is configuration; restarting reproduces it, draining ends the run |
| 2 | `B3` critical | `drain` | the run is already draining and stuck — escalate rather than restart |
| 3 | `C1` while the run is already draining | `drain` | restarting a worker on its way out is busy-work |
| 4 | `B1` / `C1` | `restart` | a fresh child is the smallest action for a crash loop or a silent hang |
| 5 | any `suspicious` verdict | `notify` | worth a human look, not an automated action |
| 6 | any unevaluated signal | `observe` | reported **even alongside a verdict** — an unjudged signal must not be swallowed |
| 7 | `unavailable` | `observe` | no judgement exists, and it is not an empty observation |
| — | `ok` | *none* (`[]`) | nothing fired |

`confidence` is a mechanical tier (`high` for a critical finding, `low` for a suspicion,
`none` for "could not judge"), not a probability. **Nothing is executed**: the judge has no
transport for actions, and the only MCP tools it may call are the three read tools.

**Known boundaries.** `last_error` only covers spawn/wait failures, so a crash is inferred
from `restart_count`/phase and never from an exit code. The judge cannot subtract the
restarts a platform itself requested (the status payload has no such field): a fleet that
is being restarted on purpose during the window can look like a crash loop — the follow-up
slice reconciles this against its action audit. And because the status payload carries no
worker spec, a drained run cannot be replayed from the judge's data alone.
