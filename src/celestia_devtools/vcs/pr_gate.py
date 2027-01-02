#!/usr/bin/env python3
"""Pre-squash-merge gate — mechanical title / head / verify-record checks that
must pass before a pull request may be squash-merged.

Background (2026-11-20 ``probe-x`` incident): a debugging probe renamed a PR
("probe-x") and the rename was never reverted.  The squash merge carried the
polluted title straight into the trunk as the commit subject — unfixable
without a force push, which the org forbids.  Two existing nets missed it:
``git log -1`` self-checks happen *after* the fact, and ``pr-merge`` / ``gh``
validate the subject the CALLER passes to ``gh pr merge`` — a bare REST merge
bypasses both.  This gate validates the PR's OWN title, refuses a head that
moved after review, and issues the merge itself from the same process, so no
human step sits between "checked" and "merged".  The GET→PUT race is closed
SERVER-SIDE as well: the merge request carries the validated head as its
``sha``, so a push landing inside those milliseconds makes the merge answer 409
instead of merging an unreviewed commit.

Checks (any failure → rc 1, merge refused):

1.  PR state == ``open``, ``mergeable`` is true, and the base branch is the
    expected one (``--base``, default ``master``).
2.  Head SHA matches ``--expect-head`` (the SHA the review rounds verified;
    a short prefix is accepted).  A push after the last review voids the
    closing verification.
3.  Title passes :func:`celestia_devtools.vcs.commit_msg.lint` — the single
    source for the org gitmoji rules (emoji, uppercase, period, English-only,
    no colon prefix, no version/filler start) — plus PR-specific extras:
    minimum length, bare probe/placeholder words, an in-title pull-request
    reference — a parenthesised ``(#N)`` in either width, or a bare ``#N`` of
    two or more digits (a bare ``#1`` is left alone: it reads as an ordinary
    cross-reference) — and a mid-title version word (zero-width characters and
    Eastern-Arabic digits are normalised first).  Two lint exemptions come
    along by design: ``Revert …`` (git revert) and the ``🔄`` period
    relaxation.  A title carrying an invisible private-use character is
    refused outright (it would land verbatim in the squash subject and has no
    legitimate place there).  Note two things about the emoji set and the
    zero-width strip: the set is lint's full gitmoji whitelist rather than the
    narrower one the workspace predecessor hard-coded (so a rarer canonical
    gitmoji passes here), and whitelist ZWJ sequences survive the zero-width
    strip while every other character **in the strip set**
    (U+200B/200C/200D/FEFF) is normalised away — including a ZWJ used to split
    a version word, a banned word or a colon prefix.  Characters outside that
    set (U+2060 word-joiner, U+00AD soft hyphen, variation selectors, …) are
    not touched: widening the set is a separate decision, not a side effect.
4.  Body carries exactly one ``verify:`` record — or, under the 2027-01-02
    feature-first ruling, exactly one ``feature-first:`` record that cites that
    ruling, pins ``head=<sha>`` and names the tests actually run — parsed by a
    faithful mirror of
    the workspace scanner (``_tools/verify_account.py``): fenced blocks are not
    records, an unclosed fence reds only when it *contains* a record, indented
    and quoted shapes are templates, the field set must be complete, duplicate
    and unknown keys are refused, counters must be integers, ``clean <=
    rounds``, hardcap/budget enums, ``post-cap`` requires ``hardcap=yes``, and
    a record hidden in a fence while another sits in prose is an ambiguous set.
    The mirror is a LOOSER-NEVER-FAIL rule: it may not accept a body the
    scanner reds (the scanner runs next, pre-merge and every 6 hours).
    On the ``c3`` lane: ``c3 >= 3`` is a floor (``c3=4`` is stronger) with
    ``rounds >= max(4, c3+1)``, and the S0–S3 counters are totals across all
    rounds (already-fixed findings included), so the clean streak — not a zero
    counter — is what proves closure.  Without ``c3`` the structural-exemption
    lane applies (``clean >= 1``, ``gates >= 1``, ``S0 == S1 == 0``; no rounds
    floor).

5.  The PR body passes :mod:`celestia_devtools.lint.body_gate` — every quantity
    and behaviour claim in its prose names a recomputable source (``MUT:<id>``,
    a ``file:line``, an inline-code span shaped like a command / flag / call /
    identifier / path, ``#PR``, an ``evidence:`` line, a URL, a checksum, a
    reading row of a readings table) or an explicit disclaimer
    (``未复算`` / ``unverified`` / ``not established`` / ``inference``). A body
    whose prose states nothing is a LOUD SKIP on stdout; an EMPTY body is a
    refusal (a probe or a truncated payload, not a description). Neither the
    signed ``--waiver`` file nor ``--no-body-gate`` is needed to pass an honest
    body; the only exception is the PR-body ``body-gate-waiver: <reason>``
    entry, read by the same parser as ``comment-gate-waiver:`` under its own
    token. ONE FAMILY, NINE MEMBERS, and every refusal stays out of the waiver
    split: the comment gate (test-file comments), this body gate (PR prose), the
    artifact gate (WIT vs bindings), the lockfile gate (same-day pins), the
    snapshot gate (a committed bundle whose sources moved), the JSX/Vue text
    gate (a comment that renders), the test-boundary gate (test blocks retired
    without a note), the lock dual-generation gate (two generations of one
    dependency that THIS pull request introduces — see
    :data:`LOCK_DUAL_GENERATION_CATEGORY` for why only the increment is
    refused) and the merged-check gate (a PR whose base lags the target base
    branch must carry a `merged-check: <reason>` declaration that the head merged
    onto that branch was compiled — see :data:`MERGED_CHECK_CATEGORY` for why a
    signature cannot substitute for that compile).

Merge (``merge`` subcommand): checks run and, only if they pass, the squash is
issued with ``commit_title`` **pinned** to the validated title (normalised, plus
`` (#N)``) so the server cannot derive a different subject from the PR's
commits.  The merge commit's subject is then read back:

*  subject matches → rc 0;
*  mismatch → rc 2 (the caller owns the sticky pollution alert);
*  commit unreadable (transport, after one retry) → rc 2 as
   ``COMMIT-GET-FAILED`` *without* claiming pollution (cannot read ≠ polluted).

This module stays repo-agnostic and only prints; turning rc 2 into a sticky
``_alerts`` marker is the caller's job.  The workspace-side
``_tools/pr_merge_gate.py`` is a shim that forwards its argv here (see
:func:`celestia_devtools.vcs.pr_gate.main`) and owns the
``pr-title-pollution.failed`` marker; ``--waiver`` passes through it unchanged.

Recorded-exception waivers (2026-11-21 user ruling): ``--waiver PATH`` accepts a
signed file that suppresses **exactly one** refusal — ``verify record c3=<n> <
3`` — for the deadlock where every review finding is fixed and the gates are
green, but the record's history carries an S1 (so the structural-exemption
lane's ``S0 == S1 == 0`` fails) and a fresh c3 streak cannot be bought without
re-running rounds the budget already rejected.  The file is
``_alerts/pr-merge-waiver-<repo-name>-<pr>.md`` and must carry ``pr:``,
``head:`` (the covered commit), ``basis:`` (≥40 characters of rationale),
``c3-not-fabricated: yes`` and ``signed: lead <YYYY-MM-DD>``; see
:func:`read_waiver`.  Everything else — title, head pin, base, state, and the
record's own well-formedness — is checked exactly as without a waiver, so a
waiver can neither excuse a polluted title nor a head that moved after review.

CLI::

    pr-merge-gate check --repo OWNER/NAME --pr 123 --expect-head SHA
    pr-merge-gate merge --repo OWNER/NAME --pr 123 --expect-head SHA
    pr-merge-gate merge … --waiver _alerts/pr-merge-waiver-<repo>-<pr>.md

``--expect-head`` is required by BOTH lanes: a check that does not say which
commit was reviewed is not evidence, so there is no "head-less check" mode.
"""

from __future__ import annotations
import argparse
import os
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from dataclasses import dataclass

#: The workspace root a ``--repo OWNER/NAME`` hint is resolved against: the family
#: keeps one checkout per repository directly under this directory (``AGENTS.md``
#: [[worktree]]). Overridable so tests can point it at a throwaway tree.
_WORKSPACE_ROOT = Path(os.environ.get("CELESTIA_WORKSPACE_ROOT", "/mnt/codespace"))

# ── PR-specific title extensions (on top of commit_msg.lint) ────────────────

MIN_TITLE_LEN = 20

# Bare probe / placeholder words — any standalone occurrence rejects the
# title.  Tokenised with [A-Za-z]+ so "testing" / "prober" / "testability"
# never false-positive.
BANNED_TITLE_WORDS = {
    "wip", "draft", "probe", "test", "tmp", "todo", "fixme",
    "t", "xxx", "placeholder"
}

# Zero-width characters stripped before matching; Eastern-Arabic digits
# normalised to ASCII so "v١2" cannot smuggle a version word.
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)
_ARABIC_INDIC = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# An in-title pull-request reference: the squash appends its own " (#N)", so a
# title that already carries one would end up duplicated.  A parenthesised form
# counts at any width; a bare form only at 2+ digits (bare "#1" reads as an
# ordinary cross-reference, see the module docstring).
_PR_REF_IN_TITLE = re.compile(r"(?:\(\s*#\s*\d+\s*\)|（\s*#\s*\d+\s*）)|#\s*\d{2,}")

# Mid-title version word: "Add v2 support." — lint's rule 4 only covers a
# version-number START, this catches the smuggled mid-sentence form.
#
# A SEMVER-LIKE token is a different thing and is allowed: AGENTS bans "v0/v1/
# v2-style" words in plans, code and PR text, but explicitly keeps external
# facts of record — `git tags` and upstream semver — verbatim. A release pin PR
# therefore legitimately reads "…at v0.3.37.", and the original pattern
# refused it, which pushed three same-day pin PRs into a rename-then-merge
# dance whose squash subject then carried the OLD title anyway.
#
# Exemption rule: a "v" followed by digits and then a DOT (v0.3.37, v1.2,
# v0.3.37-alpha) is a version FACT and passes. Everything else stays refused —
# the bare forms the rule was written for (v2, v12, v0) and their dotted
# chatter double ("v2.0 protocol") both still bite? No: a dotted form is
# exempt regardless of context, which is a KNOWN and ACCEPTED loss on a
# merge-time title gate (recorded in the PR body). There is deliberately no
# separate "long numeric release line" branch: an earlier draft carried a
# `(?!\d*\d{3})` lookahead for it, which an exhaustive probe proved
# unreachable dead code (`\d+\b` consumes the whole run, so the next group
# can never match) — a comment claiming a capability the pattern does not
# have is worse than the missing capability.
#
# Position rule (L14484): a `v` that CONTINUES a path segment or a word is not
# a version word. The original `\bv` proved too coarse on the left — `\b` holds
# between `/` and `v` (a slash is not a word character), so every title naming
# a route ("…through /v1/responses…") was refused; #636 was blocked by exactly
# that. The lookbehind replaces the boundary test with the real intent: the
# word must not open mid-token, so `/v1`, `docs/v3/readme` and a bare
# `session.v4.jsonl` pass, while `v2`, ` v 2`, `fix v1 bug`, `over-v2` (`-` is
# not excluded — a hyphen-joined form is still a version word) and `#636 v2`
# still bite.
#
# Deliberately NOT excluded: `#`. A version word attached directly to a number
# sign (`#v2`) is still banned, so excluding `#` would turn a real refusal into
# a pass. The distinguishing shape has to be the ATTACHED one: in the reported
# `#636 v2 …` the `v` follows a SPACE (the word boundary sits between the space
# and the `v`), so that title cannot tell a lookbehind that excludes `#` from
# one that does not — it refuses either way. Both shapes are pinned in the
# table test; only `#v2` actually bites.
# `.` IS excluded, for the opposite reason: `X.vN` is a file-name shape
# (`session.v4.jsonl.zstd`) whose `v` clearly starts a segment after a dot,
# and leaving it refused would keep the same false-positive family alive.
_VERSION_MID_RE = re.compile(r"(?<![\w/.])v\s?\d+\b(?!\s*\.\s*\d)", re.IGNORECASE)

# A reviewed head must be pinned to a real SHA: an empty value would silently
# switch the check off (the exact failure mode this gate exists to prevent),
# and a one-or-two character prefix matches thousands of commits, so it is not
# evidence.  Git's own abbreviation floor is 7.
MIN_HEAD_PREFIX = 7

DEFAULT_BASE = "master"

# ── verify ledger join (2026-12-08 user ruling, verify-chain closure) ────────
#
# The closing `verify:` record used to be pure self-description: no join key
# tied its numbers to any recorded run. `head=` (required in the c3 lane)
# names the tree the closing rounds ran on, and the merge-time join below
# makes "the ledger has a record" mean "a record for THE merged head exists"
# — closing the old loophole where the pre-push gate accepted any record for
# any SHA. Pilot repos (2026-11-04 ruling) block; other repos advise, and
# expanding the pilot list stays a separate user decision.
VERIFY_LEDGER_ROOT = Path("/mnt/work/verify-ledger")
_PILOT_FILE = Path("/mnt/codespace/_tools/verify-gate-pilot.txt")
_PILOT_DEFAULT = {"noa", "celestia-devtools"}

def pilot_repos() -> set[str]:
    """Repos where the verify.run ledger gate is HARD at merge time.

    Read from the workspace pilot list (the 2026-11-04 pre-push pilot owns
    that vocabulary); falls back to the founding pair when the file is
    unreadable — failing toward the known pilot, never toward open.
    """

    try:
        rows = set()

        for line in _PILOT_FILE.read_text(encoding = "utf-8").splitlines():
            line = line.strip()

            if line and not line.startswith("#"):
                rows.add(line.split("/")[-1])

        return rows or set(_PILOT_DEFAULT)
    except (OSError, UnicodeDecodeError):
        return set(_PILOT_DEFAULT)

def _ledger_has_head(repo: str, head: str, ledger_root: Path) -> bool:
    short = repo.rsplit("/", 1)[-1]
    path = ledger_root / f"{repo.split('/', 1)[0]}__{short}.jsonl"

    if not path.is_file():
        return False

    prefix = head[:MIN_HEAD_PREFIX]

    for line in path.read_text(encoding = "utf-8").splitlines():
        if not line.strip():
            continue

        try:
            rec = json.loads(line)
        except ValueError:
            continue

        if not isinstance(rec, dict):
            # A JSON array / scalar line has no .get — refuse to crash the
            # merge chain over a malformed ledger line (S2, R2 adv review).
            continue

        if str(rec.get("head") or "").startswith(prefix):
            return True

    return False

#: 2026-12-17 用户裁决 B：三件套复核报告进账本 + 闸 join（L14616 ②）。
#:
#: 在此之前，复核结论只活在 PR 正文的自述里 —— verify_account 的门自述
#: 「它证不了三次复核是否真的独立」。现在每席复核在结束时用
#: `verify_record.py record --kind sampled --agent "<lane>" --note "<lane> CLEAN head=<sha>"`
#: 往同一个 head 账本里写一条；这一格把「账本有没有记录」升级为「账本的
#: 记录有没有覆盖三类活」。它仍证不了「那份报告是否真的独立」（自述），
#: 但它证得了「三席是否真的都报过」——这正是 #3099 事故缺的那一格。
#:
#: 兼容：旧账本里没有 `agent` 类标记的记录照旧算「这条 head 有记录」，
#: 只是覆盖不了三件套——所以 pilot 仓要求三席时它们会红，非 pilot 照旧顾问。
#: One spelling per seat — `1/adv` etc. are the same seat.
LANE_CANONICAL = {"1": "adv", "2": "mut", "3": "seam", "adv": "adv", "mut": "mut", "seam": "seam"}


def _lane_tokens(value: str) -> list[str]:
    """Split a `lanes=` value into tokens. Digits split per character.

    There is exactly ONE tokenizer for the field: the shape check, the policy
    check and `_declares_lanes` all read it (2026-12-17 mutation review: the
    three used to re-split the raw string slightly differently, and
    `adv,mut,seam` — which the tokenizer truncates to `adv` — silently became
    a delta on one path and a triple on another).
    """
    out: list[str] = []

    for tok in re.split(r"[|/+ ]+", value):
        if tok:
            out.extend(list(tok) if tok.isdigit() else [tok])

    return out


def _lane_sets(tokens: list[str]) -> tuple[set[str], set[str]]:
    """`(digits, names)` — lower-cased names, so `lanes=ADV` reads like `adv`."""
    digits = {t for t in tokens if t.isdigit()}
    named = {t.lower() for t in tokens if not t.isdigit()}

    return digits, named


def _lanes_complete(value: str) -> bool:
    """True = the value names all three kinds; False = a delta; never a guess.

    A value that does not parse into known lanes returns False — the shape
    check refuses it separately, and this predicate must not turn a typo into
    a closure claim.

    *** EXACTLY one of each *** — a multiset check, not a set one: the skill
    says "必须恰好各一位", and `adv|mut|seam|adv` / `123|1` used to pass the
    set comparison (S2, seam review 2026-12-18).  Named and digit spellings are
    the same three seats, so a mixed value counts as complete when the union
    names all three exactly once.
    """
    tokens = _lane_tokens(value)

    if not tokens:
        return False

    canonical = [LANE_CANONICAL.get(t.lower()) for t in tokens]

    if (None in canonical) or (len(canonical) != 3):
        return False

    return set(canonical) == {"adv", "mut", "seam"}


def _ledger_lanes(repo: str, head: str, ledger_root: Path) -> set[str]:
    """该 head 的账本记录里出现了哪几类活（`adv` / `mut` / `seam`）。

    以记录的 `agent` 字段为准（复核者用 `verify_record record --agent <lane>`
    写入）。字段缺失或名字不在三件套词表里的记录不计入 —— 「做了复核」和
    「做了哪一类活」是两件事，后者才是三件套的判据。
    """
    short = repo.rsplit("/", 1)[-1]
    path = ledger_root / f"{repo.split('/', 1)[0]}__{short}.jsonl"

    if not path.is_file():
        return set()

    prefix = head[:MIN_HEAD_PREFIX]
    lanes: set[str] = set()

    for line in path.read_text(encoding = "utf-8").splitlines():
        if not line.strip():
            continue

        try:
            rec = json.loads(line)
        except ValueError:
            continue

        if not isinstance(rec, dict):
            continue

        if not str(rec.get("head") or "").startswith(prefix):
            continue

        # A record whose recorded run FAILED is not a green seat: counting it
        # lets a red seat satisfy the triple.  TWO writer shapes exist in the
        # ledger — `verify_record record` writes `commands[].exit` and
        # `verify_record run` writes `commands[].exit_code` (see
        # _tools/verify_record.py) — so reading only one left the other path's
        # red seats counted as green (S1, seam review 2026-12-18).
        #
        # ANY failing command disqualifies the record: `all(...)` used to turn
        # [exit 0, exit 1] into a green seat (same review).
        commands = rec.get("commands")

        if isinstance(commands, list):
            exits = []

            for command in commands:
                if not isinstance(command, dict):
                    continue

                for key in ("exit", "exit_code"):
                    value = command.get(key)

                    if isinstance(value, int):
                        exits.append(value)

            if any(e != 0 for e in exits):
                continue

        agent = str(rec.get("agent") or "").strip().lower()

        # Any token boundary counts: reviewers name their seat `rv408-adv`,
        # `adv-r1`, `mut-1864`, `seam_r1`, `seam: round 3` … and the team's
        # own names put the lane LAST (`rv408-adv` did not match a prefix
        # test; S2, adv review 2026-12-17).  Word-boundary search instead of
        # prefix matching, one alias table for all spellings.
        #
        # ONE record = ONE seat: the earliest lane word in the agent name wins.
        # A word-boundary search over every alias let a single record named
        # `adv-mut-seam` satisfy the whole triple (S2, R2 adv review), which
        # turns "three independent reports" into one self-description.
        best: tuple[int, str] | None = None

        for lane, aliases in (
                ("adv", ("adv", "adversarial")),
                ("mut", ("mut", "mutation", "变异")),
                ("seam", ("seam", "closeout", "接缝", "收口"))):
            for alias in aliases:
                match = re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", agent)

                if match and ((best is None) or (match.start() < best[0])):
                    best = (match.start(), lane)

        if best is not None:
            lanes.add(best[1])

    return lanes

def ledger_join(repo: str, head: str, *, ledger_root: str | Path | None = None, require_lanes: bool = False) -> tuple[list[str], str]:
    """Merge-time join of the closing record to the verify.run ledger.

    Returns ``(blocking_problems, advisory_note)``: pilot repos get a blocking
    problem when the ledger cannot prove a run for this head; non-pilot repos
    get an advisory line (printed, never blocks — expanding the pilot list is
    the 2026-11-04 ruling's explicit follow-up decision, not this gate's to
    make unilaterally). ``ledger_root=None`` resolves the module default at
    call time so tests can isolate the join via monkeypatch.
    """
    root = Path(ledger_root) if ledger_root is not None else VERIFY_LEDGER_ROOT

    if not head:
        # 输入完整性（R1 S2）：空 head 会让前缀比对 startswith("") 对任何账本行
        # 恒真 = 静默放行。空 head 不是「没记录」而是「没有可 join 的对象」，
        # 与 pilot 与否无关，一律阻断。
        return (["verify ledger join refused an empty head — an empty merge head "
                 "joins no evidence, and prefix-matching an empty key would pass "
                 "every record"], "")

    short = repo.rsplit("/", 1)[-1]

    if short not in pilot_repos():
        if root.is_dir() and _ledger_has_head(repo, head, root):
            return [], ""

        return [], (f"no verify.run record for head {head[:MIN_HEAD_PREFIX]} " f"(advisory — {short} is not a ledger pilot repo)")

    if not root.is_dir():
        # The pre-push pilot gate (same repos) refuses unrecorded pushes on
        # this machine; a merge of a push that bypassed it is exactly what
        # this join exists to catch, so a missing ledger must not pass
        # silently — but it is an environment problem, so the message says
        # so instead of accusing the PR.
        return ([f"verify ledger root {root} is missing on this machine — "
                 f"cannot join head evidence for pilot repo {short}"], "")

    if not _ledger_has_head(repo, head, root):
        return ([f"verify ledger carries no record for head {head[:MIN_HEAD_PREFIX]} — " f"pilot repo {short} must record its closing run (verify_record.py run)"], "")

    # 2026-12-17 用户裁决 B（L14616 ②）：pilot 仓 + 正文**声明三件套**时，账本
    # 必须覆盖三席。「有记录」不再是收口证据 —— 三份 LANE 报告才算。
    #
    # deltas are explicit: only a *complete* lanes declaration (`123` /
    # `adv|mut|seam`) turns this on.  A delta record (`lanes=mut`) is a
    # legitimate narrower statement and must not be forced to produce three
    # reports — the old substring test made `lanes=mut` require all three
    # (S1, both adv and seam reviews 2026-12-17).
    if require_lanes:
        lanes = _ledger_lanes(repo, head, root)

        missing = {"adv", "mut", "seam"} - lanes

        if missing:
            return ([f"verify ledger covers only {sorted(lanes) or '[]'} for head "
                     f"{head[:MIN_HEAD_PREFIX]} — the body declares the closure triple "
                     f"(`lanes=123`/`adv|mut|seam`) but {', '.join(sorted(missing))} "
                     f"has no recorded report; each reviewer records with "
                     f"`verify_record.py record --repo <owner>/<name> --head <sha> "
                     f"--kind sampled --exit 0 --agent <lane>` (`--note` is not a "
                     f"flag of that subcommand — put the lane in `--agent`)"], "")

    return [], ""

# ZWJ-sequence gitmojis from the lint whitelist (e.g. 🧑‍💻): the joiner is
# load-bearing inside them, so the zero-width strip must NOT eat it —
# stripping made lint report "must start with a gitmoji" for a fully compliant
# title.  The sequences are protected by SPLITTING on them and stripping only
# the surrounding pieces, so no placeholder character is ever written into the
# title: nothing can collide with a real input, nothing 1:1 with an emoji can
# be forged, and every character IN the strip set (U+200B/200C/200D/FEFF) is
# still normalised away — including a ZWJ outside a whitelist sequence ("v‍2",
# "Pr‍obe", "feat‍:").  Zero-width characters outside the set (U+2060, U+00AD,
# variation selectors) are deliberately untouched; see the module docstring.
_ZWJ_EMOJIS: tuple[str, ...] = ()  # filled lazily (needs commit_msg's whitelist)
_ZWJ_SPLIT_RE: "re.Pattern[str] | None" = None

# Distinctness is structural for whitelist entries that neither equal nor
# contain one another; an entry that *overlaps* another without being a prefix
# of it (e.g. 🧑‍💻 plus 💻‍🧑) could lose protection for the overlapped
# occurrence.  The real whitelist has exactly one ZWJ sequence, so this is a
# documented bound on the claim, not a live gap — a future entry needs the
# matcher revisited, not just the list extended.
# Private-use characters are invisible in every UI but land verbatim in the
# squash subject, and a title has no legitimate reason to carry one.
_PRIVATE_USE_RE = re.compile(
    "[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]"
)

def _zwj_splitter() -> "re.Pattern[str] | None":
    """Regex that splits a title on whitelist ZWJ sequences (odd parts kept)."""
    global _ZWJ_EMOJIS, _ZWJ_SPLIT_RE

    # Both globals are the cache; checking one alone lets a caller clear the
    # other and keep using a stale regex (the trap the sentinel-era code left
    # behind).  Clearing `_ZWJ_EMOJIS` therefore really forces a rebuild —
    # which is what a test monkeypatching the whitelist expects.
    if (_ZWJ_SPLIT_RE is None) or not _ZWJ_EMOJIS:
        from celestia_devtools.vcs.commit_msg import GITMOJI_WHITELIST

        _ZWJ_EMOJIS = tuple(sorted((e for e in GITMOJI_WHITELIST if "\u200d" in e), key = len, reverse = True))

        if _ZWJ_EMOJIS:
            alternation = "|".join(re.escape(e) for e in _ZWJ_EMOJIS)
            _ZWJ_SPLIT_RE = re.compile(f"({alternation})")

    return _ZWJ_SPLIT_RE

def _strip_invisible(title: str) -> str:
    """Strip zero-width noise and edge whitespace, keeping whitelist ZWJ
    sequences intact.

    Splitting on the whitelist sequences means the function needs no
    placeholder character, so it cannot be talked into fabricating an emoji
    from something already in the title -- the preconditions that bit the
    earlier sentinel design are gone rather than merely documented.
    """
    splitter = _zwj_splitter()

    if splitter is None:
        return title.translate(_ZERO_WIDTH).strip()

    pieces = splitter.split(title)
    return "".join(piece if index % 2 else piece.translate(_ZERO_WIDTH)for index, piece in enumerate(pieces)).strip()

def _normalise_title(title: str) -> str:
    """The form the title CHECKS run against: invisible noise stripped AND
    eastern-arabic digits transliterated, so a numeral written in another
    script is validated as the digits a reader sees."""
    return _strip_invisible(title).translate(_ARABIC_INDIC)

def _pin_title(title: str) -> str:
    """The form the squash subject is PINNED to: invisible noise stripped,
    content otherwise preserved.

    Deliberately NOT _normalise_title. The digit transliteration there is a
    CHECK convenience (a numeral cannot dodge a rule by being written in
    another script), not an edit the gate may perform on the author's title:
    pinning the transliterated form would ship a subject whose numerals
    differ from the PR title the reviewer approved -- a silent rewrite, the
    exact class this gate exists to prevent.
    """
    return _strip_invisible(title)

def title_problems(title: str, *, allow_cjk: bool = False) -> list[str]:
    """PR-title problems beyond :func:`commit_msg.lint` (empty = compliant)."""
    from celestia_devtools.vcs.commit_msg import lint

    problems: list[str] = []

    # Invisible private-use characters land verbatim in the squash subject and
    # have no legitimate place in a title — refused on sight, at any position.
    if _PRIVATE_USE_RE.search(title):
        problems.append("title contains an invisible private-use character — refused on sight")

    title = _normalise_title(title)

    if len(title) < MIN_TITLE_LEN:
        problems.append(f"title too short ({len(title)} chars) — reads as a probe/placeholder: {title!r}")

    problems.extend(lint(title, allow_cjk = allow_cjk))

    for word in re.findall(r"[A-Za-z]+", title):
        if word.lower() in BANNED_TITLE_WORDS:
            problems.append(f"title contains bare probe/placeholder word {word!r}")

    if _PR_REF_IN_TITLE.search(title):
        problems.append("title carries its own PR reference — the squash appends ' (#N)' itself")

    if _VERSION_MID_RE.search(title):
        problems.append("title contains a version word (v2-style); describe the change instead")

    return problems

# ── verify-record body check (workspace-scanner mirror) ─────────────────────
#
# Authoritative origin: the workspace scanner (`_tools/verify_account.py`),
# which runs pre-merge (skill step 6) and post-merge every 6 hours.  Keep the
# two in step when the record format evolves; this mirror must never be
# LOOSER than that detector.
# hardcap left the required set with the 2026-12-04 field law: it is
# legacy bookkeeping, validated only when present (see the enum check below).
_REQUIRED_FIELDS = ("rounds", "clean", "s0", "s1", "s2", "s3")
_RECORD_RE = re.compile(r"^[ \t>#*_+.\-`]*(?:\d+[.)][ \t]+)?[*_ \t#>.`-]*(?:verify|合计)[ \t*_`]*\**[ \t]*[:：][ \t\u3000]*" r"(?=\W*[A-Za-z][\w-]*\s*=)(\S.*?)[ \t]*$", re.IGNORECASE | re.MULTILINE)
_TOKEN_RE = re.compile(r"([A-Za-z][A-Za-z0-9_-]*)[ \t]*=[ \t]*([^\s`*（(，,；;。+]+)")
# Parallel accounting (2026-12-04 field law) — the same vocabulary
# verify_account enforces: a record may declare `parallel=3` +
# `parallel-kinds=123` and then the serial rounds floor relaxes.
_KNOWN_FIELDS = {"rounds", "clean", "s0", "s1", "s2", "s3", "hardcap", "gates", "post-cap", "c3", "doc-lint", "budget", "hardware", "gates-behavior", "gates-static", "actual", "parallel", "parallel-kinds", "head", "model", "lanes", "models"}
_COUNTER_FIELDS = ("rounds", "clean", "s0", "s1", "s2", "s3", "gates", "post-cap", "c3", "doc-lint", "actual", "parallel", "parallel-kinds")
_HARD_ROUND_CAP = 6
_HARDCAP_VALUES = {"yes", "no"}
_BUDGET_VALUES = {"ok", "exhausted@3"}

# ── recorded-exception waivers (2026-11-21 user ruling) ─────────────────────
#
# The hard ``c3 >= 3`` floor can deadlock a PR whose code and gates are green
# and whose every review finding is fixed, when its HISTORY contains an S1 (so
# the structural-exemption lane's ``S0 == S1 == 0`` requirement fails) while a
# fresh streak cannot be bought without re-running rounds the budget already
# rejected.  The waiver is the auditable escape hatch: a signed file under
# ``_alerts/`` that names the PR and the head it covers, states the basis, and
# declares that the ``verify:`` line still carries the honest ``c3`` (no
# back-filled ``c3=3``).
#
# It suppresses EXACTLY ONE refusal — ``verify record c3=<n> < 3`` — and
# nothing else: the title, the head pin, the base branch, the state and the
# record's own well-formedness are checked exactly as before, so a waiver
# cannot smuggle in a polluted title or an unreviewed head.
# Two channels, one shape: the signed ``_alerts/`` file (``--waiver``, whose one
# waivable refusal is the c3 floor) and the PR-body ``comment-gate-waiver:``
# entry (which never reaches ``split_waivable`` at all). Both are read from the
# PR the caller is merging, both must carry a real reason, and neither is ever a
# silent pass — but only the file channel names an audit artefact on disk.
WAIVER_FILENAME_TEMPLATE = "pr-merge-waiver-{repo}-{pr}.md"

def _waiver_filename_re(prefix: str) -> "re.Pattern[str]":
    """``<prefix>-<repo>-<pr>.md`` — the audit filename for one channel."""
    return re.compile(rf"^{re.escape(prefix)}-(?P<repo>[A-Za-z0-9._-]+)-(?P<pr>\d+)\.md$")

# ``owner/name`` → the file is keyed by the REPOSITORY NAME, not the owner: one
# directory (``_alerts/``) holds every repo's waivers, and the owner is always
# ``celestia-island``.
_WAIVER_FILENAME_RE = _waiver_filename_re("pr-merge-waiver")

_WAIVER_SIGNED_RE = re.compile(r"^signed:[ \t]*lead[ \t]+(?P<date>\d{4}-\d{2}-\d{2})[ \t]*$", re.IGNORECASE | re.MULTILINE)
_WAIVER_C3_DECL_RE = re.compile(r"^c3-not-fabricated:[ \t]*(?P<value>yes|no)[ \t]*$", re.IGNORECASE | re.MULTILINE)
_WAIVER_BASIS_MIN = 40
# The audit home is enforced rather than assumed: a waiver consumed from /tmp
# leaves no sticky artefact, and a channel whose whole justification is
# auditability cannot rely on the operator remembering to copy the file.  The
# check is on the directory NAME (not an absolute path) so it holds from any
# workspace root — and tests create one.
WAIVER_DIR_NAME = "_alerts"
# The single refusal a waiver may suppress.
_WAIVABLE_C3_RE = re.compile(r"^verify record c3=(?P<c3>\d+) < 3$")

#: The PR-body exception entry for comment-gate, and how it is recognised.
#: ``comment-gate-waiver: <reason>`` on one prose line (fenced blocks excluded,
#: same fence splitter as the verify record). Nothing else reaches it: the
#: signed ``--waiver`` file does NOT (its one waivable refusal stays the c3
#: floor), there is no `*` wildcard, and there is no silent fallback.
def _gate_entry_re(token: str) -> "re.Pattern[str]":
    """The body entry for one gate's waiver token, e.g. ``comment-gate-waiver``."""
    return re.compile(rf"^[ \t>#*_+.\-`]*(?:\d+[.)][ \t]+)?[*_ \t#>.`-]*{re.escape(token)}[*_`]*[ \t]*[:：][ \t\u3000]*(?P<reason>.*)$", re.IGNORECASE)

COMMENT_WAIVER_ENTRY_RE = _gate_entry_re("comment-gate-waiver")
ARTIFACT_WAIVER_ENTRY_RE = _gate_entry_re("artifact-gate-waiver")

#: A reason shorter than this is not a reason: "ok", "meh" and "n/a" all pass a
#: bare non-empty test, and a waiver channel whose bar is that low is a mute
#: button. The floor matches the signed file's ``basis:`` field, for the same
#: reason (a rationale has to be long enough to argue with).
COMMENT_WAIVER_REASON_MIN = 20
#: The category the comment-gate refusal carries internally, so the printed
#: suppression list names WHAT was waived and a reader can grep it.
COMMENT_GATE_CATEGORY = "comment-gate"
#: The FIFTH member of the family: a committed snapshot whose sources moved
#: without the snapshot (L14500 — arona #644). Its refusals ride the same
#: ``gated`` list as its four older siblings, and its category is held out of
#: the waiver split here so `--waiver` cannot reach it (see
#: :func:`split_waivable`); the constant lives with the other categories
#: because that guard reads it at import time.
SNAPSHOT_GATE_CATEGORY = "snapshot-gate"
#: The PR-BODY prose gate (``celestia_devtools.lint.body_gate``) rides the same
#: family: its category is held out of the waiver split exactly like the
#: comment gate's, its exception token is its own, and its refusals are
#: announced rather than folded into the record check.
BODY_GATE_CATEGORY = "body-gate"
#: The SIXTH member of the family: a `//` line inside JSX children or a Vue
#: template is RENDERED TEXT, not a comment (chest #3237 — a five-line layout
#: note shipped as every roster row's opening text). Its refusals ride the
#: same ``gated`` list as its five older siblings, its category is held out of
#: the waiver split here so `--waiver` cannot reach it (see
#: :func:`split_waivable`), and its one exception is the PR-body
#: ``jsx-text-gate-waiver: <reason>`` entry. The scanner is
#: :mod:`celestia_devtools.lint.jsx_text_gate`.
JSX_TEXT_GATE_CATEGORY = "jsx-text-gate"
#: The seventh member: a test file that LOST test blocks without an explicit
#: retirement (chest #3400 — a regex ate the neighbouring `it(`; the same
#: hand did it twice in one day). The scanner is
#: :mod:`celestia_devtools.lint.test_boundary`; its one release is a `+`
#: comment line `tests-retired: <exact path> — <reason>` IN THE DIFF, so no
#: body waiver exists for it and its category is held out of the waiver split.
#: A 600-merge dry run (chest / hikari / devtools, 200 each) before wiring:
#: 4 refusals, all true positives (deliberate retirements with no note), 0
#: false positives.
TEST_BOUNDARY_CATEGORY = "test-boundary"
#: The eighth member: the SAME dependency resolved in two generations inside a
#: lockfile. 'family-versions --lock-only' already reports that shape, and its
#: findings are warnings BY DESIGN (a transitive dependency can pin the split),
#: so what this gate refuses is narrower than the report: only the dual
#: generation a pull request INTRODUCES, judged by comparing the PR's base
#: against its head. The live dual generations in this family came from
#: crates.io — a published crate pins the older line — and no pull request in a
#: consumer repository can move that pin, so refusing those would put master
#: itself on red and teach the lane to pass the break-glass flag on every merge
#: (2026-12-27 ruling). Its category is held out of the waiver split like its
#: seven older siblings, and its one release is the break-glass
#: --no-lock-dual-generation flag.
LOCK_DUAL_GENERATION_CATEGORY = "lock-dual-generation"
#: The root lockfiles this gate compares, in the order it reads them.
LOCK_DUAL_GENERATION_FILES = ("Cargo.lock", "pnpm-lock.yaml")
#: The ninth member: a pull request whose base lags the target base branch
#: (`--base`, default `master`) and whose body carries no `merged-check: <reason>`
#: declaration that the head merged onto that branch was compiled (L14688 —
#: entelecheia #1118 gave
#: `ServerState::handle_agent_report_reply` a fifth parameter, #1119 still called
#: it with four, the two PRs had different bases, and GitHub merge-tree's "no
#: conflict" answer only proved the TEXT merged: master's lib-test failed E0061
#: after both landed). Merge-tree clean is not compile evidence. Why no waiver:
#: the refusal asks for evidence that someone compiled the merged tree, which is
#: a fact about a run, not a permission a signature can grant — a signed
#: `--waiver` file cannot substitute for that compile, so its category is held
#: out of the waiver split like its eight older siblings and there is no
#: PR-body waiver entry either. Its break-glass is --no-merged-check for when the
#: compare endpoint is unavailable. This gate reads the declaration only; it never
#: runs cargo or vue-tsc.
MERGED_CHECK_CATEGORY = "merged-check-gate"
#: An indented markdown code block. The verify record refuses the same shape for
#: the same reason: it is a template someone copied, not a decision. The rule is
#: the RECORD's own: any tab in the lead, or a lead of four or more characters
#: (``body_problems``'s ``"\t" in lead or len(lead) >= 4``) — a narrower regex
#: let ``"\t  entry"`` through and the two lanes disagreed (round 6).
COMMENT_WAIVER_INDENT_RE = re.compile(r"^(?:\t| {4,})\S")

def _is_indented(line: str) -> bool:
    """True when ``line`` sits in a markdown code block (the record's own rule)."""
    lead = line[: len(line) - len(line.lstrip())]
    return ("\t" in lead) or (len(lead) >= 4)

#: GitHub appends this line (and stops) when a diff endpoint truncates a large
#: PR. A truncated diff is exactly the "green line that certifies nothing"
#: shape, so seeing it is a refusal rather than a partial verdict.
_DIFF_TRUNCATED_RE = re.compile(r"^\[truncated[^\]]*\]$", re.MULTILINE)

@dataclass(frozen = True)
class waiver:
    """A validated recorded-exception grant (one PR, one head SHA)."""

    path: Path
    repo: str
    pr: int
    head: str
    signed: str

# Zero-width characters a rationale could hide behind.  ``str.strip()`` only
# removes whitespace, so 40 U+200B characters would otherwise pass the floor.
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff\u2060"), None)

def _visible_len(text: str) -> int:
    """Characters that are neither whitespace nor zero-width."""
    return sum(1 for char in text.translate(_INVISIBLE) if not char.isspace())

def _visible_len_text(text: str) -> str:
    """``text`` with zero-width characters removed (the reason floor sees this)."""
    return text.translate(_INVISIBLE)

def _is_iso_date(value: str) -> bool:
    """A real calendar date (``datetime.date.fromisoformat`` rejects 2026-02-30)."""
    import datetime

    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False

    return True

def _waiver_field(text: str, key: str) -> str | None:
    """The value of a ``key: value`` line, or ``None`` when the line is absent."""
    match = re.search(rf"^{re.escape(key)}:[ \t]*(?P<value>.*)$", text, re.IGNORECASE | re.MULTILINE)
    return match.group("value").strip() if match else None

def read_waiver(path: str | Path, *, repo: str, pr: int, head: str, prefix: str = "pr-merge-waiver") -> tuple[waiver | None, list[str]]:
    """Validate a recorded-exception file; return ``(grant, problems)``.

    The file must be ``_alerts/<prefix>-<repo-name>-<pr>.md`` and carry:

    * ``pr: <N>``                 — matching ``--pr``;
    * ``head: <sha>``             — the head this waiver covers (a prefix of the
      payload head is accepted, the same rule ``--expect-head`` uses);
    * ``basis: <text>``           — at least :data:`_WAIVER_BASIS_MIN` characters
      of rationale (which rounds ran, whether findings were cleared, that the
      gates are green on that SHA);
    * ``c3-not-fabricated: yes``  — the declaration that the ``verify:`` line
      still records the real ``c3``;
    * ``signed: lead <YYYY-MM-DD>`` — the sign-off.

    ``prefix`` selects the channel: ``pr-merge-waiver`` (the ``--waiver`` c3
    floor) or ``comment-gate-waiver`` (the PR-body comment-gate exception).
    Everything else — fields, floor, audit home, mismatch behaviour — is shared,
    so a hardening lands on both channels by construction.

    Anything missing or mismatched is a refusal; a waiver that does not apply is
    never treated as "no waiver needed".
    """
    waiver_path = Path(path)
    problems: list[str] = []
    repo_name = repo.rsplit("/", 1)[-1]
    template = prefix + "-{repo}-{pr}.md"

    if not waiver_path.is_file():
        return None, [f"waiver {waiver_path}: not a readable file"]

    if waiver_path.parent.name != WAIVER_DIR_NAME:
        return None, [f"waiver {waiver_path}: must live in a {WAIVER_DIR_NAME!r} directory — a waiver consumed from elsewhere leaves no sticky audit artefact"]

    name_match = _waiver_filename_re(prefix).match(waiver_path.name)

    if not name_match:
        return None, [f"waiver {waiver_path.name}: name must be {template.format(repo='<repo>', pr='<pr>')}"]

    if name_match.group("repo").lower() != repo_name.lower():
        problems.append(f"waiver {waiver_path.name}: names repo {name_match.group('repo')!r}, this merge is {repo_name!r}")

    if int(name_match.group("pr")) != pr:
        problems.append(f"waiver {waiver_path.name}: names PR {name_match.group('pr')}, this merge is #{pr}")

    if problems:
        return None, problems

    try:
        text = waiver_path.read_text(encoding = "utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        # UnicodeDecodeError is a ValueError, not an OSError: catching only
        # OSError let a non-UTF-8 waiver crash the gate with a traceback (still
        # fail-closed, but the operator gets no "this file is unusable" line).
        return None, [f"waiver {waiver_path}: unreadable ({exc})"]

    field_pr = _waiver_field(text, "pr")

    if field_pr is None:
        problems.append(f"waiver {waiver_path.name}: missing a `pr:` line")
    elif field_pr != str(pr):
        problems.append(f"waiver {waiver_path.name}: `pr: {field_pr}` does not match #{pr}")

    field_head = _waiver_field(text, "head")
    wanted_head = (head or "").strip()

    if field_head is None:
        problems.append(f"waiver {waiver_path.name}: missing a `head:` line")
    elif not wanted_head:
        problems.append(f"waiver {waiver_path.name}: the PR payload carries no head SHA to match")
    elif not re.fullmatch(r"[0-9a-f]{7,40}", field_head.lower()):
        problems.append(f"waiver {waiver_path.name}: `head: {field_head}` is not a commit SHA")
    elif not (wanted_head.startswith(field_head.lower()) or (wanted_head == field_head)):
        problems.append(f"waiver {waiver_path.name}: `head: {field_head[:12]}` does not match the PR head {wanted_head[:12]}")

    basis = _waiver_field(text, "basis") or ""

    if (len(basis) < _WAIVER_BASIS_MIN) or (_visible_len(basis) < _WAIVER_BASIS_MIN):
        problems.append(f"waiver {waiver_path.name}: `basis:` needs at least {_WAIVER_BASIS_MIN} characters of rationale, got {len(basis)}")

    decl = _WAIVER_C3_DECL_RE.search(text)

    if decl is None:
        problems.append(f"waiver {waiver_path.name}: missing `c3-not-fabricated: yes` (the verify line must keep the recorded c3, never a back-filled 3)")
    elif decl.group("value").lower() != "yes":
        problems.append(f"waiver {waiver_path.name}: `c3-not-fabricated: {decl.group('value')}` — a waiver may not bless a fabricated c3")

    signed = _WAIVER_SIGNED_RE.search(text)

    if signed is None:
        problems.append(f"waiver {waiver_path.name}: missing the sign-off line `signed: lead <YYYY-MM-DD>`")
    elif not _is_iso_date(signed.group("date")):
        problems.append(f"waiver {waiver_path.name}: `signed: … {signed.group('date')}` is not a real date")

    if problems:
        return None, problems

    assert signed is not None  # narrowing for type checkers; problems handles None
    return (waiver(path = waiver_path, repo = repo, pr = pr, head = field_head.lower(), signed = signed.group("date")), [])

def split_waivable(problems: list[str]) -> tuple[list[str], list[str]]:
    """Split ``(blocking, waivable)``; the only waivable refusal is ``c3<3``.

    A refusal carrying any gated-category prefix (comment-gate, body-gate,
    lockfile-gate, snapshot-gate, jsx-text-gate, test-boundary,
    lock-dual-generation, merged-check-gate) is NEVER waivable, whatever
    ``_WAIVABLE_C3_RE`` happens to say. That check lives HERE
    rather than at the call site on purpose: review rounds 3 and 4 each broke
    the guarantee by editing the CALLER (widen the regex, move one statement,
    and the signed ``--waiver`` file suppressed an unanchored claim). A property
    that survives a refactor of its caller has to be implemented in the callee.

    The category clauses are deliberate belt-and-braces: with an unwidened
    regex the generic ``else`` blocks such a refusal anyway, so removing ONLY
    the clause an outside observer cannot see it — the visible consequence is
    the widened regex (a gate refusal shaped like a waivable string), which is
    what ``test_the_body_category_is_never_waivable`` and the round-3 report
    exercise. The clause also carries the intent for the next reader.
    """
    blocking: list[str] = []
    waivable: list[str] = []

    for problem in problems:
        # The lockfile gate joins the family R2: its refusals are as structural
        # as the comment gate's, so the signed --waiver file cannot reach them.
        # The merged-check gate joins the family last: its refusal asks for evidence
        # of a compile, not permission, so the signed --waiver file cannot reach it.
        if (problem.startswith(COMMENT_GATE_CATEGORY) or problem.startswith(BODY_GATE_CATEGORY) or problem.startswith(LOCKFILE_GATE_CATEGORY) or problem.startswith(SNAPSHOT_GATE_CATEGORY) or problem.startswith(JSX_TEXT_GATE_CATEGORY) or problem.startswith(TEST_BOUNDARY_CATEGORY) or problem.startswith(LOCK_DUAL_GENERATION_CATEGORY) or problem.startswith(MERGED_CHECK_CATEGORY)):
            blocking.append(problem)
        elif _WAIVABLE_C3_RE.match(problem):
            waivable.append(problem)
        else:
            blocking.append(problem)

    return blocking, waivable

def _split_fences(text: str) -> tuple[list[str], list[str], bool]:
    """Split fenced lines from prose; ``(fenced, prose, unclosed)``."""
    fenced: list[str] = []
    prose: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    for line in text.splitlines():
        stripped = line.strip()
        core = re.sub(r"^(?:>\s*)+|^[-*+]\s+", "", stripped)

        if fence_char is None:
            m = re.match(r"(`{3,}|~{3,})", core)

            if m:
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                fenced.append(line)
                continue

            prose.append(line)
        else:
            fenced.append(line)

            if core and (set(core) == {fence_char}) and (len(core) >= fence_len):
                fence_char = None

    return fenced, prose, fence_char is not None

def _strip_decoration(text: str) -> str:
    """Drop markdown emphasis / inline-code markers before tokenising."""
    return text.replace("*", "").replace("`", "").strip()

@dataclass(frozen = True)
class comment_grant:
    """A ``comment-gate-waiver: <reason>`` entry read from the PR body.

    ``entry`` is the raw line and ``reason`` the text after the colon; ``None``
    means "the body carries none". A malformed entry (too short a reason, or
    two entries) is a PROBLEM, never an implicit grant.
    """

    entry: str
    reason: str

def comment_waiver(body: str) -> tuple[comment_grant | None, list[str]]:
    """Read the PR-body comment-gate exception; ``(grant, problems)``.

    See :func:`_gate_waiver` — the parser is shared with the artifact gate so
    the two channels cannot drift into different floors, fence rules or
    one-entry discipline.
    """
    return _gate_waiver(body, "comment-gate-waiver")

def body_waiver(body: str) -> tuple[comment_grant | None, list[str]]:
    """Read the PR-body body-gate exception; ``(grant, problems)``.

    The SAME parser as ``comment-gate-waiver:`` (:func:`_gate_waiver`) under its
    own token: one entry, prose only, the same 20-character reason floor, so the
    two channels cannot drift into different rules. One token per gate keeps
    waiving one from silently waiving the other.
    """
    return _gate_waiver(body, "body-gate-waiver")

def _prose_entries(body: str, token: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Prose lines matching one :func:`_gate_entry_re` entry; ``(entries, indented)``.

    ONE parser for every PR-body entry channel: the waiver tokens
    (`comment-gate-waiver:` / `body-gate-waiver:` / ...) and the
    `merged-check:` declaration all call this, so the fence exclusion, the cheap
    token prescreen, the indentation rule (``COMMENT_WAIVER_INDENT_RE``'s shape:
    a tab or four-plus spaces) and the line-shape match cannot drift into
    different rules. ``entries`` is ``[(stripped_line, raw_reason)]`` in body
    order — reasons are left unstripped of decoration and zero-width characters so
    each caller applies its own floor; ``indented`` is the stripped lines whose
    indented mention the waiver channel refuses.
    """
    entry_re = _gate_entry_re(token)
    _fenced, prose, _unclosed = _split_fences(body)
    entries: list[tuple[str, str]] = []
    indented: list[str] = []

    for raw_line in prose:
        stripped = raw_line.strip()

        # Cheap prefix test first: the loose pattern matches too much for a scan
        # that runs over every line of every PR body.
        if re.search(re.escape(token), stripped, re.IGNORECASE):
            lead = raw_line[: len(raw_line) - len(raw_line.lstrip())]

            if ("\t" in lead) or (len(lead) >= 4):
                indented.append(stripped)
                continue

            match = entry_re.match(raw_line)

            if match:
                entries.append((stripped, match.group("reason").strip()))

    return entries, indented

def _gate_waiver(body: str, token: str) -> tuple[comment_grant | None, list[str]]:
    """Read one gate's PR-body exception; ``(grant, problems)``.

    This is the ONE channel that may exempt a gate refusal (the signed
    ``--waiver`` file cannot: its waivable set stays exactly the ``c3 < 3``
    floor, and ``split_waivable`` proves it). The entry is deliberately a
    different token per gate, on a different surface, so waiving a gate is a
    visible act in the PR text a maintainer reads — not a hidden flag.

    Fenced blocks are excluded (an entry in a code fence is a template, not a
    grant); an indented entry is excluded for the same reason (the verify
    record refuses that shape too); two entries are refused (a PR gets one
    exception per gate, not a list); a reason below
    :data:`COMMENT_WAIVER_REASON_MIN` is refused, zero-width characters first.
    The entry scan itself is :func:`_prose_entries`, shared with the
    merged-check declaration so the fence / indentation rules cannot drift.
    """
    entry_re = _gate_entry_re(token)
    fenced, prose, unclosed = _split_fences(body)
    entries, indented = _prose_entries(body, token)

    problems: list[str] = []

    if indented and (not entries):
        return None, [f"{indented[0]!r} sits in an indented code block — it reads as a template, not a grant"]

    if indented and entries:
        return None, [f"{token} appears as prose AND in an indented code block ({len(indented)} indented) — one grant, stated once"]

    if unclosed and any(entry_re.match(line) for line in [*prose, *fenced]):
        return None, [f"{token} sits in an unclosed code fence — an unfinished template must not become a grant"]

    if not entries:
        return None, problems

    if len(entries) > 1:
        return None, [f"body carries {len(entries)} {token} entries (one exception per PR; say why in a sentence, not in a list)"]

    entry, reason = entries[0]
    reason = _visible_len_text(_strip_decoration(reason))

    if len(reason) < COMMENT_WAIVER_REASON_MIN:
        return None, [f"{entry!r}: the reason is {len(reason)} characters, below the {COMMENT_WAIVER_REASON_MIN}-character floor — a waiver needs an argument"]

    return comment_grant(entry = entry, reason = reason), problems

# ── feature-first merge evidence (2027-01-02 user ruling) ──────────────────
#
# The ruling replaced the three-seat review as a merge PRECONDITION for feature
# work: an owner may squash-merge once the feature is ready and the local gates
# and tests really ran, with the evidence written down.  The old `verify:`
# record cannot express that shape (its rounds/clean/S0-S3 fields are review
# counters), so it gets its own prose record.  It is not a waiver: nothing is
# suppressed, the record is the merge evidence itself.  A body carries ONE
# closing record — either the clean-streak `verify:` record or one
# `feature-first:` record, never both.
FEATURE_FIRST_ENTRY_TOKEN = "feature-first"
FEATURE_FIRST_REASON_MIN = 40
_FEATURE_FIRST_RULING_DATE = "2027-01-02"
_FEATURE_FIRST_RULING_RE = re.compile(r"用户功能优先裁决|功能优先裁决|feature[- ]first\s+ruling", re.IGNORECASE)
_FEATURE_FIRST_TEST_RE = re.compile(r"(?i)(test|tests|测试|实测|实跑|cargo|pytest|vitest|selftest)")
_FEATURE_FIRST_RESULT_RE = re.compile(r"(?i)(passed|\bpass\b|通过|成功|rc\s*=\s*0|exit\s*(?:code\s*)?0|green|绿|\bOK\b)")
_FEATURE_FIRST_HEAD_RE = re.compile(r"(?i)\bhead[ \t]*=[ \t]*([0-9a-f]{7,40})\b")

def feature_first_declaration(body: str) -> tuple[str, str] | None:
    """The first prose ``feature-first:`` entry as ``(line, reason)``, or None."""
    entries, _indented = _prose_entries(body, FEATURE_FIRST_ENTRY_TOKEN)

    if not entries:
        return None

    stripped, raw_reason = entries[0]
    return stripped, _visible_len_text(_strip_decoration(raw_reason))

def feature_first_head(body: str) -> str | None:
    """The ``head=<sha>`` pinned by the first feature-first record, if any."""
    declaration = feature_first_declaration(body)

    if declaration is None:
        return None

    _line, reason = declaration
    match = _FEATURE_FIRST_HEAD_RE.search(reason)
    return match.group(1).lower() if match else None

def feature_first_problems(body: str) -> tuple[bool, list[str]]:
    """Validate the optional feature-first record; ``(valid_record, problems)``.

    Only called when the body carries no ``verify:`` record.  The shape rules
    mirror the verify record's fence/indent discipline: a fence or an indented
    line is a template, exactly one prose entry is required, and the reason has
    to be a real argument — it names the ruling, pins the merged head and says
    which tests ran and what they returned.
    """
    problems: list[str] = []
    entry_re = _gate_entry_re(FEATURE_FIRST_ENTRY_TOKEN)
    fenced, prose, unclosed = _split_fences(body)
    entries, indented = _prose_entries(body, FEATURE_FIRST_ENTRY_TOKEN)
    fenced_hits = [line.strip() for line in fenced if entry_re.match(line)]

    if fenced_hits:
        if unclosed:
            problems.append("code fence never closes — an unfinished template must not become a record")
        else:
            problems.append("a feature-first record hides inside a fenced block — keep exactly the prose record")

    if indented:
        problems.append("feature-first record sits in an indented code block — it reads as a format template, not a record; move it into the prose")

    if not entries:
        return False, problems

    if len(entries) > 1:
        problems.append(f"body carries {len(entries)} feature-first records (exactly one required)")
        return False, problems

    entry, raw = entries[0]
    reason = _visible_len_text(_strip_decoration(raw))

    if len(reason) < FEATURE_FIRST_REASON_MIN:
        problems.append(f"{entry!r}: the feature-first reason is {len(reason)} characters, below the {FEATURE_FIRST_REASON_MIN}-character floor — it needs the ruling, head and test evidence")

    if (_FEATURE_FIRST_RULING_DATE not in reason) or (not _FEATURE_FIRST_RULING_RE.search(reason)):
        problems.append("feature-first record must cite the 2027-01-02 用户功能优先裁决 (the ruling date and the ruling itself)")

    if not _FEATURE_FIRST_HEAD_RE.search(reason):
        problems.append("feature-first record must pin head=<sha> (the tree the tests ran on)")

    if not (_FEATURE_FIRST_TEST_RE.search(reason) and _FEATURE_FIRST_RESULT_RE.search(reason)):
        problems.append("feature-first record must name the tests actually run and their result (e.g. 'ran cargo test ...: 62 passed') — a bare 'tested' is not evidence")

    return (not problems), problems

def body_problems(body: str) -> list[str]:
    """Verify-record problems in a PR body (empty = exactly one clean record)."""
    problems: list[str] = []
    fenced, prose, unclosed = _split_fences(body)

    # The comment-gate exception is validated here so a malformed one is
    # refused at merge time — before anything runs the comment gate — instead of
    # being discovered as "the gate still says no" with no explanation. The
    # snapshot gate joins the list for exactly that reason: its entry is the
    # newest way to ask for an exception, so a thin one must say so rather than
    # leave the author staring at a refusal that quotes the fix they did write.
    for grant_fn in (comment_waiver, artifact_waiver, body_waiver, lockfile_waiver, snapshot_waiver, jsx_text_waiver):
        _grant, waiver_problems = grant_fn(body)
        problems.extend(waiver_problems)

    record_lines: list[tuple[str, str]] = []

    for raw_line in prose:
        m = _RECORD_RE.search(raw_line)

        if not m:
            continue

        # The authority strips emphasis / inline-code markers from EVERY
        # record (verify_account.parse_text), not just the whole-line-backtick
        # form — applying it conditionally made the mirror diverge both ways
        # (`c3=3*4` accepted here, `h*ardcap=no` refused here).
        raw = _strip_decoration(m.group(1))
        lead = raw_line[: len(raw_line) - len(raw_line.lstrip())]
        shape = ""

        if ("\t" in lead) or (len(lead) >= 4):
            shape = "indented code block"
        elif raw_line.lstrip().startswith(">") or re.match(r"^[-*+]\s*>", raw_line.lstrip()):
            shape = "block quote"

        record_lines.append((raw, shape))

    # A record inside a fence is never a record: with prose alongside it the set
    # is ambiguous, and an unclosed fence that swallowed one is an unfinished
    # template.  Scan with the SAME matcher the authority uses (a prefix test
    # misses `verify:rounds=…`, `**verify:** …` and numbered forms); an
    # unclosed fence that swallows nothing is harmless and stays accepted.
    if any(_RECORD_RE.search(line) for line in fenced):
        if unclosed:
            problems.append("code fence never closes — an unfinished template must not become a record")
        else:
            problems.append("a verify record hides inside a fenced block — keep exactly the prose record")

    if len(record_lines) == 0:
        feature_valid, feature_issues = feature_first_problems(body)
        problems.extend(feature_issues)

        if feature_valid:
            return problems

        if not feature_issues:
            problems.append("body carries no `verify:` record and no `feature-first:` merge record (the clean-streak merge record or the 2027-01-02 feature-first evidence)")

        return problems

    if len(record_lines) > 1:
        problems.append(f"body carries {len(record_lines)} verify records (exactly one required)")
        return problems

    feature_entries, _feature_indented = _prose_entries(body, FEATURE_FIRST_ENTRY_TOKEN)

    if feature_entries:
        problems.append("body carries both a `verify:` record and a feature-first merge record (one closing record required)")
        return problems

    raw, shape = record_lines[0]

    if shape:
        problems.append(f"verify record sits in a {shape} — it reads as a format template, " "not a record; move it into the prose")
        return problems

    fields: dict[str, str] = {}

    for tok in _TOKEN_RE.finditer(raw):
        key = tok.group(1).lower().replace("_", "-")
        key = "post-cap" if key in {"postcap", "post-cap"} else key

        if key in fields:
            problems.append(f"verify record has a duplicate field {key!r}")
            return problems

        value = tok.group(2).rstrip(".,;)")
        fields[key] = value.lower() if key in {"hardcap", "budget"} else value

    missing = [k for k in _REQUIRED_FIELDS if k not in fields]

    if missing:
        return problems + [f"verify record is missing fields {missing} (placeholder template?)"]

    unknown = [k for k in fields if k not in _KNOWN_FIELDS]

    if unknown:
        return problems + [f"verify record has unknown fields {unknown} (typo or policy change?)"]

    # Counters must be integers BEFORE anything converts them — the authority
    # returns on the first non-integer, so a body like `c3=3）` is a clean
    # malformed_record there and must never raise here.
    numbers: dict[str, int] = {}

    for key in _COUNTER_FIELDS:
        if key not in fields:
            continue

        if not re.fullmatch(r"\d+", fields[key]):
            return problems + [f"verify record field {key}={fields[key]!r} is not a non-negative integer"]

        numbers[key] = int(fields[key])

    rounds = numbers["rounds"]
    clean = numbers["clean"]

    if rounds < 1:
        problems.append("verify record rounds must be >= 1")

    # 2026-12-04: the rounds hard cap is GONE (轮次不设上限) — the authority
    # (verify_account) dropped both the rounds cap and the actual cap when
    # the budget/hardcap bookkeeping became legacy; this mirror follows.
    if clean > rounds:
        problems.append(f"verify record clean={clean} > rounds={rounds}")

    # hardcap is OPTIONAL now (validated only when present — the same
    # presence-conditional the authority uses); hardcap=yes is contradictory
    # with a streak under the old cap floor, and post-cap only follows it.
    if ("hardcap" in fields) and (fields["hardcap"] not in _HARDCAP_VALUES):
        problems.append(f"verify record hardcap={fields['hardcap']!r} must be yes or no")

    if ("budget" in fields) and (fields["budget"] not in _BUDGET_VALUES):
        problems.append(f"verify record budget={fields['budget']!r} must be ok or exhausted@3")

    if (fields.get("hardcap") == "yes") and (rounds < _HARD_ROUND_CAP):
        problems.append(f"verify record hardcap=yes requires rounds >= {_HARD_ROUND_CAP}, got {rounds}")

    if (numbers.get("post-cap", 0) > 0) and (fields.get("hardcap") != "yes"):
        problems.append("verify record post-cap>0 requires hardcap=yes (post-cap only follows the cap)")

    # `actual=<n>` — the total rounds actually run when they exceeded the
    # capped bookkeeping (2026-11-24 debt-13 ruling).  The authority
    # (`_tools/verify_account.py`) has accepted it since then; this mirror
    # refused it as an unknown field, so an honest hardcap record like
    # akivili #123's (`rounds=6 … c3=3` after 8 real rounds) could not pass
    # the merge chain without silently dropping the field.  Same predicates
    # as the authority — keep the two in step when the format evolves.
    if "actual" in fields:
        # The counter loop has already validated and populated this key (an
        # unparsable actual returned before reaching here), so direct
        # indexing is total — and deliberately NOT `.get(..., 0)`: the
        # authority's absence semantics are "absent means the record's own
        # rounds", never zero, and encoding a zero default here would make
        # the block's arithmetic silently wrong if the guard above were
        # ever refactored away.
        actual = numbers["actual"]

        if actual < rounds:
            problems.append(f"verify record actual={actual} < rounds={rounds} (actual is the total really run; it cannot be smaller)")

        if actual < (clean + 1):
            problems.append(f"verify record actual={actual} < clean+1={clean + 1} ({clean} clean rounds cannot fit in fewer)")

        if ("c3" in fields) and (actual < (numbers["c3"] + 1)):
            problems.append(f"verify record actual={actual} < c3+1={numbers['c3'] + 1} (the streak must fit in the rounds really run)")
        # 2026-12-04: no upper cap on actual — the authority dropped the
        # over-cap/hardcap bookkeeping relation together with the rounds cap
        # ("硬顶取消后 actual 不再有上限").

    if ("hardware" in fields) and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", fields["hardware"]):
        problems.append(f"verify record hardware={fields['hardware']!r} is not a registry hw-id")

    # `head=<sha-prefix>` — the join key between the body's claim and the
    # verify.run ledger (2026-12-08 ruling): without it the closing numbers
    # can never be tied to the recorded run that supposedly produced them.
    # REQUIRED in the c3 lane (code/behavior runs are exactly what the ledger
    # records); optional in the structural lane (doc-tooling runs are not
    # ledgered). check_pr cross-checks the value against the PR's real head.
    if "c3" in fields:
        head_field = fields.get("head")

        if not head_field:
            problems.append("verify record is missing fields ['head'] (the ledger join key: the head SHA the closing rounds ran on)")
        elif not re.fullmatch(r"[0-9a-f]{7,64}", head_field):
            problems.append(f"verify record head={head_field!r} is not a hex SHA prefix ({MIN_HEAD_PREFIX}..64 chars)")

    # `model=<provider/model>` — which model family ran the closing reviews
    # (2026-12-08 heterogeneous-review pilot). Optional; only the shape is
    # policed so a typo surfaces instead of silently meaning nothing.
    if ("model" in fields) and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,63}", fields["model"]):
        problems.append(f"verify record model={fields['model']!r} is not provider/model")

    # A value the tokenizer truncated is worse than a value it refused: the
    # record would read as a *delta* (`lanes=adv` out of `adv,mut,seam`) and
    # the triple policy would never fire.
    #
    # The predicate is GENERIC — it does not enumerate separator characters
    # (the enumerated version missed `;` `；` `。` `(` `（`).  But "raw
    # segment != parsed value" is NOT the same thing as truncation: the
    # tokenizer legitimately rstrips `. , ; )` and the record shell may wrap
    # the field in parens or trail a parenthetical, so a naive prefix test
    # refused `lanes=123.` / `(lanes=adv|mut|seam)` / `lanes=123（见 #1234）`
    # (S1, heterogeneous adv review 2026-12-18 — a false positive introduced by
    # the first version of this guard).
    #
    # What actually matters: the residue after the parsed value still names a
    # lane (or, for models=, a provider/model) — that is the silent downgrade.
    #
    # Case-INSENSITIVE and whitespace-TOLERANT on the key: the tokenizer
    # allows `key[ \\t]*=[ \\t]*value` and lower-cases every key, so the guard
    # must match that shape or it simply does not see the field
    # (`lanes = adv,mut,seam` slipped through — S2, same review).
    for sep_key in ("lanes", "models"):
        raw_segment = re.search(rf"(?i)\b{sep_key}[ \t]*=[ \t]*(\S+)", raw)

        if raw_segment is None:
            continue

        residue = raw_segment.group(1)
        parsed = fields.get(sep_key)

        if parsed is None:
            # The tokenizer produced no value at all (the field starts with an
            # excluded character — `lanes=,123`): the declaration vanished
            # entirely and the triple gate never ran (S2, same review).
            problems.append(f"verify record {sep_key}= has no readable value — the tokenizer dropped the field entirely (everything before the first separator is also a separator); write `{sep_key}=123` / `{sep_key}=adv|mut|seam`")
            continue

        tail = residue[residue.find(parsed) + len(parsed):] if parsed in residue else residue

        # A COMPLETE declaration is already doing its job — whatever trails it
        # is prose (`lanes=123（见adv复核）`).  The silent downgrade only
        # matters when the parse produced a narrower reading.
        already_whole = _lanes_complete(parsed) if sep_key == "lanes" else (parsed.count("/") >= 2)

        names_a_seat = (not already_whole) and (
            re.search(r"(?i)(?<![a-z0-9])(adv|mut|seam)(?![a-z0-9])", tail) is not None
            if sep_key == "lanes"
            else ("/" in tail)
        )

        if names_a_seat:
            problems.append(f"verify record {sep_key}= value is truncated by the record tokenizer — everything after the first separator is silently dropped, so the value reads as {parsed!r} (write `lanes=123` / `lanes=adv|mut|seam`; models with `|`)")
    # the tokenizer reads `lanes=adv` and leaves the two bare words unparsed
    # (S3, mutation review 2026-12-17).  The `|`-with-spaces spelling is the
    # same split.  The predicate is deliberately NARROW — only the moment right
    # after the `lanes=` value — because a bare-word test over the whole record
    # refused legitimate prose (`… lanes=mut head=… adv rv408` — S2, adv review).
    lane_after = re.search(r"(?i)\blanes[ \t]*=[ \t]*[^\s`（(，;]+\s+\|?\s*(adv|mut|seam)(?![a-z0-9])", raw)

    if "lanes" in fields and lane_after:
        problems.append("verify record splits the lanes value with whitespace — the tokenizer treats whitespace as a field separator, so only the first lane is read (join them with `|` and no spaces, e.g. `lanes=adv|mut|seam`)")

    if "lanes" in fields:
        lane_tokens = _lane_tokens(fields["lanes"])
        known_lanes = {"adv", "mut", "seam", "1", "2", "3"}
        bad = [t for t in lane_tokens if t.lower() not in known_lanes]

        if (not lane_tokens) or bad:
            problems.append(f"verify record lanes={fields['lanes']!r} names unknown lane(s) {bad or '(empty)'}")
        else:
            # Two legal shapes: ONE named seat (`lanes=mut` — a delta record)
            # or the exact triple.  A single DIGIT is not a seat: `1`/ `2`/
            # `3` are the numbering the triple uses, so a lone digit reads as
            # "started writing the triple and stopped" — the authority has
            # always refused it (lanes_incomplete) and this mirror used to pass
            # it through the len==1 exemption, a new divergence (S1,
            # heterogeneous adv review 2026-12-18).
            single_named = (len(lane_tokens) == 1) and (not lane_tokens[0].isdigit())

            if (not single_named) and (not _lanes_complete(fields["lanes"])):
                problems.append(f"verify record lanes={fields['lanes']!r} is not one lane of each kind (write 123 or adv|mut|seam for the triple — exactly one of each — or a single lane NAME for a delta; a lone digit is not a seat)")

    if "models" in fields:
        # Separator is `|` only: the token splitter eats commas, so
        # `models=a/x,b/y` would arrive here as just `a/x` — a single family.
        model_tokens = [t for t in re.split(r"[| ]+", fields["models"]) if t]
        bad = [t for t in model_tokens if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,63}", t)]

        if (not model_tokens) or bad:
            problems.append(f"verify record models={fields['models']!r} has an invalid entry {bad or '(empty)'} (each must be provider/model, separated by |)")

    # 2026-12-17 收口三件套策略（mirror of verify_account._lane_policy）:
    # `lanes=123` (or adv|mut|seam) is the closure declaration and requires
    # gate evidence + a clean record; a single lane name is a delta record.
    if "lanes" in fields and _lanes_complete(fields["lanes"]):
        if numbers.get("gates", 0) < 1:
            problems.append(f"verify record lanes={fields['lanes']!r} but gates=0 (the triple needs green gates on the frozen SHA)")

        # `clean` = the number of review rounds with no unfixed blocker. Three
        # green reports cannot be written with zero of them — the comment said
        # so before the check existed (S2, seam review 2026-12-18).
        if clean < 1:
            problems.append(f"verify record lanes={fields['lanes']!r} declares the closure triple with clean=0 — three green reports are at least one clean round")

        if (numbers.get("s0", 1) != 0) or (numbers.get("s1", 1) != 0):
            problems.append(f"verify record lanes={fields['lanes']!r} with S0={numbers.get('s0', 0)} S1={numbers.get('s1', 0)} (unfixed blockers cannot declare closure)")

        # T2 heterogeneity lives INSIDE the closure-triple branch: the
        # authority reaches it only through `_lane_policy` (a lanes record),
        # so judging it unconditionally here refused valid old c3 records
        # that carried models= (S2, adv + seam reviews 2026-12-17).
        if "models" in fields:
            families = {m.split("/", 1)[0].lower() for m in re.split(r"[| ]+", fields["models"]) if m}

            if len(families) < 2:
                problems.append(f"verify record models={fields['models']!r} names only one provider family (T2 heterogeneity needs >=2)")

    if problems:
        return problems

    # A lanes record never falls through to the structural exemption: the
    # authority returns from its lanes branch without those extra clauses,
    # so a delta record with clean=0 was RED here and GREEN there (S2, seam
    # review 2026-12-17). Same verdict both sides: lanes present = judged by
    # the lanes policy alone.
    if "lanes" in fields:
        return problems

    if "c3" not in fields:
        # Structural-exemption lane (doc tooling): no streak proves closure, so
        # the record itself must be clean and show the gates really ran.
        if (clean < 1) or (numbers.get("gates", 0) < 1):
            problems.append("structural exemption needs clean>=1 and gates>=1")

        if (numbers.get("s0", 1) != 0) or (numbers.get("s1", 1) != 0):
            problems.append("structural exemption needs S0=S1=0 (unfixed reds never exempt)")

        return problems

    c3 = numbers["c3"]

    if c3 < 3:
        problems.append(f"verify record c3={c3} < 3")

    # Parallel accounting (mirror of verify_account): `parallel=3` names a
    # three-reviewer batch covering one reviewer of each kind, and it is only
    # honoured when the record is actually clean across the floor — a
    # `parallel=3` on a dirty record is a wash switch, not an exemption. The
    # batch still counts toward rounds (rounds >= c3), replacing the serial
    # rounds >= max(4, c3+1) (whose extra +1 exists because a serial streak
    # must include the author's own round).
    parallel = numbers.get("parallel", 0)

    if parallel and (parallel != 3):
        problems.append(f"verify record parallel={parallel}; the parallel batch is exactly 3")

    if parallel == 3:
        kinds = fields.get("parallel-kinds", "")

        # The authority is order-blind: any digit multiset covering all three
        # kinds accepts ("321", "1123", …), so the mirror compares sets too.
        if set(kinds) != {"1", "2", "3"}:
            problems.append(f"verify record parallel-kinds={kinds!r} is not one reviewer of each kind (1/2/3 in any order)")

        if clean < c3:
            problems.append(f"verify record parallel={parallel} with clean={clean} < c3={c3}")

    if parallel:
        if rounds < c3:
            problems.append(f"verify record rounds={rounds} < c3={c3} (the parallel batch still counts toward rounds)")
    elif rounds < max(4, c3 + 1):
        problems.append(f"verify record rounds={rounds} < max(4, c3+1)")

    return problems

# ── PR-level checks ──────────────────────────────────────────────────────────

def _record_fields(body: str) -> dict[str, str]:
    """The single prose record's fields, or ``{}`` when the body is not
    exactly one clean prose record (those shapes are already reported by
    :func:`body_problems`; this exists so check-level cross-checks can read
    fields without duplicating the fence/shape logic).
    """
    fenced, prose, _unclosed = _split_fences(body)
    hits = []

    for line in prose:
        m = _RECORD_RE.search(line)

        if m:
            hits.append((m, line))

    if len(hits) != 1:
        return {}

    m, line = hits[0]
    raw = _strip_decoration(m.group(1))
    lead = line[: len(line) - len(line.lstrip())]

    if ("\t" in lead) or (len(lead) >= 4) or line.lstrip().startswith(">"):
        return {}

    fields: dict[str, str] = {}

    for tok in _TOKEN_RE.finditer(raw):
        fields[tok.group(1).lower().replace("_", "-")] = tok.group(2).rstrip(".,;)")

    return fields

def check_pr(pr: dict, expect_head: str | None = None, *, allow_cjk: bool = False, base: str = DEFAULT_BASE) -> list[str]:
    """All merge-blocking problems of one PR payload (empty = merge allowed)."""
    problems: list[str] = []
    title = pr.get("title") or ""
    head = (pr.get("head") or {}).get("sha") or ""
    base_ref = (pr.get("base") or {}).get("ref") or ""

    if pr.get("state") != "open":
        problems.append(f"PR state={pr.get('state')!r}, not open")

    if pr.get("draft") is True:
        problems.append("PR is a draft — publish it before merging")

    mergeable = pr.get("mergeable")

    if mergeable is None:
        problems.append("mergeable is unknown (GitHub still computing) — retry in a few seconds")
    elif mergeable is not True:
        problems.append(f"mergeable={mergeable} — conflicts or branch protection refuse the merge")

    if not base_ref:
        problems.append("PR payload carries no base branch — refusing to merge blind")
    elif base_ref != base:
        problems.append(f"PR targets {base_ref!r}, the gate only merges into {base!r}")

    if not expect_head:
        # Fail closed: an empty pin means "no evidence supplied", never "no
        # check needed" — every other empty input here is refused for the same
        # reason, and treating "" as "not supplied" is precisely how the
        # reviewed-head check would switch itself off.
        problems.append("no reviewed head SHA supplied — the closing verification is unverified")
    elif len(expect_head) < MIN_HEAD_PREFIX:
        problems.append(f"reviewed head {expect_head!r} is shorter than {MIN_HEAD_PREFIX} characters — " "too little evidence to pin a commit")
    elif not ((head == expect_head) or head.startswith(expect_head)):
        problems.append(f"head SHA {head[:12]} does not match the reviewed {expect_head[:12]} — " "pushed after the last review, closing verification void")

    problems.extend(title_problems(title, allow_cjk = allow_cjk))
    problems.extend(body_problems(pr.get("body") or ""))

    # The body's `head=` names the tree the closing rounds ran on; the PR
    # payload carries the tree actually being merged. When both exist they
    # must name the same commit — a record for a different tree is evidence
    # about something else entirely (2026-12-08 verify-chain closure; this is
    # the merge-time half of the join, the ledger half is `_gate`'s
    # ledger_join for pilot repos).
    body_head = _record_fields(pr.get("body") or "").get("head")

    if body_head and head and not (head.startswith(body_head) or body_head.startswith(head)):
        detail = f"verify record head={body_head!r} does not match the PR head " f"{head[:MIN_HEAD_PREFIX]} — the record describes a different tree than the one being merged"
        problems.append(detail)
    elif body_head and not head:
        # R1 S2: record names a tree while the payload names none — nothing to
        # join, which is a refusal (fail-closed), never a silent skip.
        problems.append(f"PR payload carries no head SHA — the verify record names "
                        f"{body_head!r} but there is nothing to join it to")

    feature_head = feature_first_head(pr.get("body") or "")

    if feature_head and head and not (head.startswith(feature_head) or feature_head.startswith(head)):
        problems.append(f"feature-first record head={feature_head!r} does not match the PR head {head[:MIN_HEAD_PREFIX]} — the record describes a different tree than the one being merged")
    elif feature_head and not head:
        problems.append(f"PR payload carries no head SHA — the feature-first record names {feature_head!r} but there is nothing to join it to")

    return problems

# ── gh plumbing (subprocess — gh carries its own auth) ───────────────────────

_STATUS_LINE = re.compile(r"^HTTP/\S+\s+(\d{3})\b")

def gh_api(endpoint: str, *, method: str = "GET", payload: dict | None = None, runner = None, accept: str | None = None, raw: bool = False) -> tuple[int, dict, str]:
    """``gh api`` call returning ``(http_status, parsed_body, stderr)``.

    ``gh api`` exits 0 for every 2xx and does NOT print the numeric status, so
    the status is read from the ``-i`` header block (``HTTP/2.0 200 OK``).
    A non-zero exit means the request failed and the exit code is reported
    when no status line exists.  Never raises (rc 127 = gh unusable).

    Two arguments exist for the comment gate's diff read:

    * ``accept`` — the media type (``application/vnd.github.diff``);
    * ``raw`` — return the body VERBATIM under ``{"_raw": <text>}`` instead of
      parsing it as JSON (a diff is not JSON, and ``json.loads`` would turn the
      whole evidence into ``{}`` and read as "no findings").
    """
    cmd = ["gh", "api", "-i", endpoint]

    if accept:
        cmd.extend(["-H", f"Accept: {accept}"])

    if (payload is not None) or (method != "GET"):
        cmd.extend(["-X", method])

    if payload is not None:
        cmd.extend(["--input", "-"])

    call = runner or subprocess.run

    try:
        probe = call(cmd, input = json.dumps(payload)if payload is not None else None, capture_output = True, text = True, encoding = "utf-8", errors = "replace", check = False)
    except OSError as exc:
        return 127, {}, str(exc)

    stdout = probe.stdout or ""
    status = 0
    body_text = stdout

    if stdout.startswith("HTTP/"):
        head, _, rest = stdout.partition("\n\n")
        m = _STATUS_LINE.match(head)

        if m:
            status = int(m.group(1))

        body_text = rest

    if not status:
        # No header block (old gh / a stub): a clean exit means "it worked".
        status = 200 if probe.returncode == 0 else probe.returncode

    if raw:
        return status, {"_raw": body_text}, (probe.stderr or "").strip()

    try:
        parsed = json.loads(body_text) if body_text.strip() else {}
    except json.JSONDecodeError:
        parsed = {}

    if not isinstance(parsed, dict):
        parsed = {"_raw": parsed}

    return status, parsed, (probe.stderr or "").strip()

# ── CLI ──────────────────────────────────────────────────────────────────────

def _failure_detail(status: int, body: dict, stderr: str) -> str:
    """Human detail for a failed call; never dresses an exit code as HTTP."""
    # 126/127 are the shell's "not executable" / "not found" codes and collide
    # with the HTTP range, so the launcher codes are excluded explicitly.
    looks_http = (100 <= status <= 599) and (status not in (126, 127))

    if looks_http:
        return f"http={status} {json.dumps(body)[:200] if body else ''}".rstrip()

    return f"transport failure (gh exit {status}) {stderr or 'no stderr'}"

def comment_gate_problems(repo: str, pr: int, head: str, *, branch: str = "", runner = None) -> list[str]:
    """Behaviour claims in this PR's test comments that name no mutation.

    The check itself lives in :mod:`celestia_devtools.lint.comment_gate`; this
    function owns only the *plumbing* — which endpoint to read, how to tell a
    cut body from a real one, and the refusal wording — so the merge chain gains
    one call and the scanner stays a pure, separately tested module.

    The evidence is the PR's unified diff (``Accept: application/vnd.github.diff``
    on ``/pulls/<n>``), NOT the per-file patches from ``/files``: a patch list
    is paginated per FILE and a PR over 300 files is truncated with no marker,
    which would silently exempt the tail. The diff endpoint has the same trap
    at 3000 lines, and that one is detectable — a truncated body ends in
    ``[truncated …]`` and this function refuses instead of certifying the part
    it happened to see.

    A PR that touches no test file is a *skip*, announced on stdout: the gate
    has nothing to judge there, and a silent pass would make the green line
    mean nothing. So is a PR that touches test files but adds no comment line
    of its own (#371 — a formatting-only change): the scanner reports that skip
    only when an independent re-count of the diff agrees, and it is announced
    the same way here rather than printed as a green "all anchored".
    """
    # py-style-ok: no-block-imports: imported here, not at module scope, so the
    # merge gate keeps its import time down; the same lazy contract as core/cli.py.
    from celestia_devtools.lint import comment_gate

    status, payload, stderr = gh_api(f"repos/{repo}/pulls/{pr}", runner = runner, accept = "application/vnd.github.diff", raw = True)

    if status != 200:
        return [f"{COMMENT_GATE_CATEGORY}: cannot read the PR diff " f"({_failure_detail(status, payload, stderr)}) — refusing blind"]

    diff_text = payload.get("_raw") if isinstance(payload, dict) else payload

    if not isinstance(diff_text, str) or not diff_text.strip():
        return [f"{COMMENT_GATE_CATEGORY}: the PR diff is empty or unreadable — refusing blind"]

    if _DIFF_TRUNCATED_RE.search(diff_text):
        return [f"{COMMENT_GATE_CATEGORY}: GitHub truncated the PR diff for a large PR — " "refusing to certify a diff the API cut short; split the PR, or release it " "with the comment-gate waiver entry in the body"]

    if not any(comment_gate.is_test_path(path) for path in _diff_paths(diff_text)):
        print(f"⏭️  {COMMENT_GATE_CATEGORY}: no test-file changes in #{pr} — nothing to judge")
        return []

    # `root`/`rev` are what let the scanner read the file behind a diff: its
    # docstring state lives in the WHOLE file, and a hunk shows only what
    # changed. Without them every diff whose first hunk starts past line 1 is
    # refused with "line 1 is not shown by the patch" — that is the shape that
    # would refuse almost every PR in the family, TS or Python alike. `head` is
    # this function's own argument (the PR head SHA); the checkout is resolved
    # the same way the other gates resolve theirs, and a tree that cannot name
    # the commit leaves the pair empty so the scanner falls back to its honest
    # hunk-only refusal instead of inventing a state.
    # Only Python files need the file text (a JS/TS comment cannot span hunks),
    # so a checkout that lacks this PR's head is a refusal only when such a file
    # is actually in the diff — a TS-only PR must not be blocked by it.
    needs_file_text = any(_needs_file_text(path) for path in _diff_paths(diff_text))
    root, root_problems = _comment_gate_root(head, required = needs_file_text, branch = branch, repo_hint = repo)

    if root_problems:
        # A resolver refusal is final.
        return root_problems

    if (root is None) and needs_file_text:
        # There is no checkout to read and this diff needs one: "nothing to
        # report" would be a silent pass, and skipping the call would also skip
        # the scanner's own refusal. Say it here — a refusal, never an empty list.
        return [f"{COMMENT_GATE_CATEGORY}: cannot read the file text this diff needs (no git checkout here, or the PR head {head!r} is empty/unusable) — refusing rather than certifying a docstring state it never read"]

    # `root is None` WITHOUT `needs_file_text` (a JS/TS-only diff) still reaches
    # the scanner: none of its lines need file text, so the hunk-only walk is the
    # correct and complete judgement, not a degraded one.
    report = comment_gate.check_diff(diff_text, root = root, rev = head)

    if report.skipped:
        print(f"⏭️  {COMMENT_GATE_CATEGORY}: {report.skipped}")

    # BOTH halves of the verdict, not just the claims: the scanner also refuses
    # "zero scanned comment lines" and "zero vocabulary hits", and those are its
    # defence against a mis-typed pattern reading as green. Forwarding only
    # `report.claims` silently disabled that defence in the one place it exists
    # for — found in review round 2.
    return [f"{COMMENT_GATE_CATEGORY}: {claim.render()}" for claim in report.claims] + [
        f"{COMMENT_GATE_CATEGORY}: {problem}" for problem in report.problems
    ]

def body_gate_problems(body: str, *, runner = None) -> list[str]:
    """Quantities and behaviour claims in this PR's body that name no source.

    The scan lives in :mod:`celestia_devtools.lint.body_gate`; this function
    owns only the merge-chain contract — the category prefix that keeps the
    refusals out of the waiver split, and the LOUD SKIP for a body that states
    nothing (an ordinary description must not be turned into a red, and a
    silent pass would make the green line mean nothing).

    The body is the one the merge payload carries: no second fetch, so the
    text judged here is the text that will be merged.
    """
    # py-style-ok: no-block-imports: lazy, the same contract as the comment gate.
    from celestia_devtools.lint import body_gate

    if not (body or "").strip():
        return [f"{BODY_GATE_CATEGORY}: the PR body is empty — an empty body is either a probe or a truncated payload; write the body"]

    result = body_gate.check_body(body)

    # The printed channel reaches the merge log too: an exemption the author
    # claimed with `body-gate-ok:` must be visible in the run that merges, or
    # the directive is a silent pass inside the very chain it guards.
    for line, reason in result.directives:
        if len(reason) >= body_gate.DIRECTIVE_REASON_MIN:
            print(f"🔓 {BODY_GATE_CATEGORY}-ok (PR body:{line}): {reason}")

    if result.skipped:
        print(f"⏭️  {BODY_GATE_CATEGORY}: {result.skipped}")

    return [f"{BODY_GATE_CATEGORY}: {stmt.render()}" for stmt in result.findings] + [f"{BODY_GATE_CATEGORY}: {problem}" for problem in result.problems]

def jsx_text_gate_problems(repo: str, pr: int, head: str, *, branch: str = "", runner = None) -> list[str]:
    """Rendered-comment lines (``//`` inside JSX children / Vue templates) this
    PR would add.

    The scan lives in :mod:`celestia_devtools.lint.jsx_text_gate`; this function
    owns the merge-chain contract — the category prefix that keeps the refusals
    out of the waiver split, the LOUD skip for a diff with no frontend file, and
    the checkout hand-off for `.vue` block state (the same lazy root/rev
    contract the comment gate runs for `.py` text).

    The evidence is the PR's unified diff (``Accept: application/vnd.github.diff``
    on ``/pulls/<n>``), NOT the per-file patches from ``/files``: a patch list
    is paginated per FILE and a PR over 300 files is truncated with no marker,
    which would silently exempt the tail — the same trap the comment gate
    documents, so the same refusal applies here.
    """
    # py-style-ok: no-block-imports: lazy, the same contract as the comment gate.
    from celestia_devtools.lint import jsx_text_gate

    status, payload, stderr = gh_api(f"repos/{repo}/pulls/{pr}", runner = runner, accept = "application/vnd.github.diff", raw = True)

    if status != 200:
        return [f"{JSX_TEXT_GATE_CATEGORY}: cannot read the PR diff ({_failure_detail(status, payload, stderr)}) — refusing blind"]

    diff_text = payload.get("_raw") if isinstance(payload, dict) else payload

    if not isinstance(diff_text, str) or not diff_text.strip():
        return [f"{JSX_TEXT_GATE_CATEGORY}: the PR diff is empty or unreadable — refusing blind"]

    if _DIFF_TRUNCATED_RE.search(diff_text):
        return [f"{JSX_TEXT_GATE_CATEGORY}: GitHub truncated the PR diff for a large PR — refusing to certify a diff the API cut short; split the PR"]

    paths = _diff_paths(diff_text)

    if not any(path.lower().endswith((".tsx", ".jsx", ".vue")) for path in paths):
        print(f"⏭️  {JSX_TEXT_GATE_CATEGORY}: no .tsx/.jsx/.vue changes in #{pr} — nothing to judge")
        return []

    # A `.vue` block state is a WHOLE-FILE fact: without the new-side text an
    # added `//` line cannot be told from a script's real comment, so the
    # checkout is REQUIRED when a .vue file is in the diff. A `.tsx`/`.jsx`
    # judgement is hunk-local (one line of context), so a TS-only PR must not
    # be blocked by a missing checkout — the same asymmetry as the comment
    # gate's `.py`/JS split.
    # The checkout is REQUIRED only when a `.vue` section actually adds a
    # comment-shaped line: whole-file block state is what judging that line
    # needs, and demanding it for a `.vue` edit that adds no comment line
    # refused legitimate PRs in checkout-less runs (adv round 1, S2). The
    # pre-test lives on the scanner (cheap diff walk), same module as the
    # judgement it feeds.
    needs_file_text = jsx_text_gate.vue_needs_text(diff_text)
    root, root_problems = _comment_gate_root(head, required = needs_file_text, branch = branch, repo_hint = repo)

    if root_problems:
        # A resolver refusal is final. The resolver is the comment gate's, so
        # its strings carry that category AND its wording (`docstring state`,
        # an advice to use the `comment-gate-waiver` channel) — relabel both,
        # or a `.vue` refusal would read as `comment-gate:` in the merge log
        # and point the author at a waiver channel that cannot suppress it
        # (adv rounds 1 and delta, S2).
        relabelled = []

        for problem in root_problems:
            text = problem.replace(COMMENT_GATE_CATEGORY + ":", JSX_TEXT_GATE_CATEGORY + ":", 1)
            text = text.replace("the docstring state behind this diff is unknowable", "the template/script block state behind this diff is unknowable")
            text = text.replace("the comment-gate waiver entry in the body", "the `jsx-text-gate-waiver:` entry in the body")
            relabelled.append(text)

        return relabelled

    if (root is None) and needs_file_text:
        return [f"{JSX_TEXT_GATE_CATEGORY}: cannot read the .vue file text this diff needs (no git checkout here, or the PR head {head!r} is empty/unusable) — refusing rather than guessing the template block state"]

    result = jsx_text_gate.check_diff(diff_text, root = root, rev = head)

    if result.skipped:
        print(f"⏭️  {JSX_TEXT_GATE_CATEGORY}: {result.skipped}")

    for path, line, reason in result.directives:
        print(f"🔓 {JSX_TEXT_GATE_CATEGORY}-ok ({path}:{line}): {reason}")

    return [f"{JSX_TEXT_GATE_CATEGORY}: {item.render()}" for item in result.findings] + [f"{JSX_TEXT_GATE_CATEGORY}: {problem}" for problem in result.problems]

def test_boundary_problems(repo: str, pr: int, head: str, *, branch: str = "", runner = None) -> list[str]:
    """Test files that lost test blocks with no explicit retirement in the diff.

    The scan lives in :mod:`celestia_devtools.lint.test_boundary`; this function
    owns the merge-chain contract only — the category prefix that keeps the
    refusals out of the waiver split (the release is a comment IN the diff, so
    there is no body entry to suppress them with), the LOUD skip for a PR that
    touches no test file, and the same diff endpoint and truncation refusal the
    comment gate documents. No checkout is needed: the judgement is whole in the
    diff. `head` and `branch` are accepted for signature parity with the other
    gate functions and are not read.
    """
    # py-style-ok: no-block-imports: lazy, the same contract as the comment gate.
    from celestia_devtools.lint import comment_gate, test_boundary

    status, payload, stderr = gh_api(f"repos/{repo}/pulls/{pr}", runner = runner, accept = "application/vnd.github.diff", raw = True)

    if status != 200:
        return [f"{TEST_BOUNDARY_CATEGORY}: cannot read the PR diff ({_failure_detail(status, payload, stderr)}) — refusing blind"]

    diff_text = payload.get("_raw") if isinstance(payload, dict) else payload

    if not isinstance(diff_text, str) or not diff_text.strip():
        return [f"{TEST_BOUNDARY_CATEGORY}: the PR diff is empty or unreadable — refusing blind"]

    if _DIFF_TRUNCATED_RE.search(diff_text):
        return [f"{TEST_BOUNDARY_CATEGORY}: GitHub truncated the PR diff for a large PR — refusing to count blocks in a diff the API cut short; split the PR"]

    # A test file deleted OUTRIGHT is out of the scanner's scope (#438): whole-
    # file deletions are a product decision, not a neighbour a regex ate. Out
    # of scope must not mean out of sight — git splits a rename into delete+add
    # once similarity drops under 50 %, so a test file moved out of test-land
    # can look exactly like this and the scanner drops the deletion's loss
    # (adv lane: the merge chain passed it without printing a word). Announce
    # every outright deletion; whether to demand a release for it is a
    # scanner-scope decision, recorded as such.
    for section in comment_gate.split_diff_sections(diff_text):
        _old_path, new_path = comment_gate._section_paths(section)

        if (new_path is not None) and comment_gate.is_test_path(new_path) and any(raw.startswith("deleted file mode") for raw in section[1:]):
            print(f"⏭️  {TEST_BOUNDARY_CATEGORY}: {new_path} deleted outright — whole-file deletion is outside this gate's scope (#438); its test blocks are not counted")

    # BOTH sides of every path: the scanner counts `-` openers on the OLD path,
    # so a test file renamed OUT of test-land (x.test.ts -> docs.md) losing its
    # blocks is refused by the scanner while a new-side-only pre-test printed
    # the loud skip and PASSED the merge (adv lane: a silent bypass).
    touched = [side for old, new in comment_gate.iter_diff_files(diff_text) for side in (old, new) if side]

    if not any(comment_gate.is_test_path(path) for path in touched):
        print(f"⏭️  {TEST_BOUNDARY_CATEGORY}: no test-file changes in #{pr} — nothing to count")
        return []

    losses, retired, cannot_judge = test_boundary.scan_diff(diff_text)
    problems = test_boundary.judge(losses, retired, cannot_judge)

    # `judge()` prints each release it honours; this adds only what it cannot
    # know: a note that names NO loss is stale, and staying silent about it made
    # an unbacked `tests-retired:` line a cheaper anchor-free hatch than
    # `comment-gate-ok:` — any claim could ride there unmentioned (adv lane).
    for path, reason in sorted(retired.items()):
        if (path not in losses) or (losses[path].net <= 0):
            print(f"⚠️  {TEST_BOUNDARY_CATEGORY}: unused release for {path} — no net test-block loss in this diff ({reason})")

    return [f"{TEST_BOUNDARY_CATEGORY}: {problem.removeprefix(TEST_BOUNDARY_CATEGORY + ': ')}" for problem in problems]

def _lock_text_at(repo: str, name: str, ref: str, *, runner = None) -> tuple[str | None, str]:
    """``(text, problem)`` for lockfile ``name`` at commit ``ref``.

    ``(None, "")`` is the one benign absence: a repository with no Rust or Node
    side, or a base that predates the lockfile the PR adds. Every other status
    is a problem, because an unreadable lock is not an absent one — reading the
    second as "no findings" is exactly the green line that certifies nothing.

    The file is read through the contents endpoint BY REF, so both commits are
    judged without a checkout: the gate runs wherever the caller stands, and a
    base commit this clone never fetched cannot read as "no lockfile here".
    """
    status, payload, stderr = gh_api(f"repos/{repo}/contents/{name}?ref={ref}", runner = runner, accept = "application/vnd.github.raw", raw = True)

    if status == 404:
        return None, ""

    if status != 200:
        return None, f"cannot read {name} at {ref[:12]} ({_failure_detail(status, payload, stderr)})"

    # With `raw=True` the body IS the file, verbatim under `_raw`.
    text = (payload or {}).get("_raw") if isinstance(payload, dict) else payload

    if (not isinstance(text, str)) or (not text.strip()):
        return None, f"{name} at {ref[:12]} came back empty"

    return text, ""

def lock_dual_generation_problems(repo: str, pr: int, base: str, head: str, *, runner = None) -> list[str]:
    """The dual generations THIS pull request introduces, and only those.

    *The ruling (2026-12-27): refuse only what the PR newly introduces.*
    `family-versions --lock-only` can see a lockfile that links two generations
    of one dependency, and the family decided that shape belongs in the merge
    chain — but for the increment only: a dual generation that already exists at
    the PR's base is REPORTED, never refused. That is not a courtesy. The live
    dual generations in this family came from crates.io — a published crate pins
    the older line, so every consumer inherits the split (plana 0.16.0 published
    a `kirino-config ^0.9` dependency while the workspace moved to 0.10) — and no
    pull request in a consumer repository can move that pin. A gate that refused
    them would be red on `master` itself, and a gate that is red on trunk is a
    gate the lane learns to break-glass on every merge.

    *What is compared.* The same finding set at two commits — the PR's base
    (`base.sha` from the payload) and its head. `check_pr` has already refused
    an `--expect-head` that disagrees with the payload, so `head` is the commit
    the merge would land. The two sets are compared by the finding itself
    (subject + message), which is stable across the two reads because both are
    produced by one parser from root-relative paths: a finding present at both
    ends cancels, and a SECOND generation appearing beside a pre-existing one
    changes the message and therefore does not.

    *Scope.* The repository-root `Cargo.lock` and `pnpm-lock.yaml` — the two
    files a cargo or pnpm invocation in the root workspace consumes. A nested
    workspace's lock (`fuzz/Cargo.lock`) is the CLI's job
    (`family-versions --lock-only <root>` walks the whole tree); finding nested
    locks here would need a recursive tree listing whose size this gate cannot
    bound, and a silently truncated listing is the failure mode this family
    keeps paying for.

    Three answers, and the third is loud: a finding at the head but not at the
    base REFUSES by name (crate, both generations, and that this PR introduced
    it), a finding at both is REPORTED as pre-existing, and a pair with nothing
    at either end is a skip that says which files were compared.
    """
    # py-style-ok: no-block-imports: lazy, the same contract as the other gates.
    from celestia_devtools.repo import family_versions

    if not base:
        # No `base.sha` in the payload: there is nothing to compare the head
        # against, so there is no increment to judge. Inert, and said out loud —
        # a fixture payload must not turn every merge in the family red.
        print(f"⏭️  {LOCK_DUAL_GENERATION_CATEGORY}: the PR payload carries no base commit SHA — no base lockfile to compare this head against, nothing judged")
        return []

    base_locks: dict[str, str] = {}
    head_locks: dict[str, str] = {}

    for name in LOCK_DUAL_GENERATION_FILES:
        for ref, taken in ((base, base_locks), (head, head_locks)):
            text, problem = _lock_text_at(repo, name, ref, runner = runner)

            if problem:
                return [f"{LOCK_DUAL_GENERATION_CATEGORY}: {problem} — refusing rather than comparing a lockfile nobody read"]

            if text is not None:
                taken[name] = text

    if not (base_locks or head_locks):
        print(f"⏭️  {LOCK_DUAL_GENERATION_CATEGORY}: neither the base nor this head carries {' or '.join(LOCK_DUAL_GENERATION_FILES)} — this repository has no root lockfile to compare, nothing judged")
        return []

    # A lock present at one end only is compared against an absent one: that is
    # the right comparison (every generation it carries IS new to this PR), but
    # it is worth a line, so a reader is never surprised that a repository that
    # just gained a lockfile was judged on it.
    for name in LOCK_DUAL_GENERATION_FILES:
        if (name in base_locks) != (name in head_locks):
            only = "this head" if name in head_locks else "the base"
            print(f"ℹ️ {LOCK_DUAL_GENERATION_CATEGORY}: {name} exists only at {only} — it is compared against an absent lockfile, so every generation in it counts as new")

    def findings_of(locks: dict[str, str]):
        cargo = {name: text for name, text in locks.items() if name.endswith("Cargo.lock")}
        pnpm = {name: text for name, text in locks.items() if name.endswith("pnpm-lock.yaml")}

        return family_versions.lock_findings_from_texts(cargo, pnpm)

    def dual_generations(findings):
        return [finding for finding in findings if finding.kind in family_versions.LOCK_DUAL_GENERATION_KINDS]

    base_findings = findings_of(base_locks)
    head_findings = findings_of(head_locks)

    # A lockfile that did not parse produced its own warning, and comparing a set
    # that was never read would certify nothing: that REFUSES, whatever the set
    # difference says.
    unreadable = [finding for finding in (*base_findings, *head_findings) if finding.kind == family_versions.LOCK_UNREADABLE]

    if unreadable:
        return [f"{LOCK_DUAL_GENERATION_CATEGORY}: {finding.record.subject}: {finding.record.message} — refusing rather than certifying a lockfile that did not parse" for finding in unreadable]

    def key(finding) -> tuple[str, str]:
        return finding.record.subject, finding.record.message

    base_dual = dual_generations(base_findings)
    head_dual = dual_generations(head_findings)
    carried = {key(finding) for finding in base_dual}
    fresh = [finding for finding in head_dual if key(finding) not in carried]

    for finding in head_dual:
        if key(finding) in carried:
            print(f"ℹ️ {LOCK_DUAL_GENERATION_CATEGORY}: {finding.crate} already resolved to more than one generation at the base ({finding.record.subject}) — pre-existing, upstream-caused; reported, never refused")

    if not head_dual and not base_dual:
        compared = ", ".join(sorted(set(base_locks) | set(head_locks)))
        print(f"⏭️  {LOCK_DUAL_GENERATION_CATEGORY}: no dependency resolves to two generations at the base or at this head ({compared}) — nothing to refuse")
        return []

    if base_dual and not head_dual:
        print(f"ℹ️ {LOCK_DUAL_GENERATION_CATEGORY}: the dual generation(s) the base carried are gone at this head — nothing to refuse")

    return [f"{LOCK_DUAL_GENERATION_CATEGORY}: this PR introduces it — {finding.crate} now resolves to more than one generation ({finding.record.subject}: {finding.record.message})" for finding in fresh]

def merged_check_declaration(body: str) -> tuple[str, str] | None:
    """The first prose `merged-check:` declaration in ``body``, or ``None``.

    Same surface family as the waiver entries (:func:`_gate_entry_re` under its
    own token `merged-check`) with one deliberate difference: this is a record of
    where the head-merged-onto-target tree was compiled, not a permission, so the
    reason is held to NON-EMPTY (zero-width stripped first) rather than the
    waiver's 20-character floor. The FIRST non-indented, non-fenced prose line
    matching the entry shape is the declaration; fenced blocks and indented lines
    are templates and are ignored — an unrelated unclosed fence or an indented
    mention elsewhere in the body must not reject a valid declaration in the
    prose (review 450 S2-3). Each entry is one physical line, so a reason is
    single-line by construction.
    """
    entries, _indented = _prose_entries(body, "merged-check")

    if not entries:
        return None

    stripped, raw_reason = entries[0]
    return stripped, _visible_len_text(_strip_decoration(raw_reason))

def merged_check_problems(repo: str, pr: int, base_sha: str, head_sha: str, body: str, *, base: str = DEFAULT_BASE, runner = None) -> list[str]:
    """Require a `merged-check:` declaration when this PR's base lags the target branch.

    *Why (L14688).* entelecheia #1118 added a fifth parameter to
    `ServerState::handle_agent_report_reply`; #1119 still called it with four.
    The two pull requests had different bases and were merged adjacent, each one
    green on its own gate — GitHub's merge-tree answer "no conflict" only proves
    the TEXT merged, not that the merged tree compiles. The lesson the ledger
    recorded: the later PR must compile its head merged onto the current target
    branch (at least `cargo check --tests` / `vue-tsc`) before the merge gate.
    This gate makes the DECLARATION of that run mandatory; it is read-only and
    never runs cargo or vue-tsc itself (running a build inside the merge gate
    would make the gate the compiler, not the witness).

    *Target branch.* `base` is the merge target the caller validated
    (`--base`, default `master`); the compare and every message name that
    branch, so a repository whose trunk is `main` (celestia-island.github.io,
    .github) is judged against `main` rather than failing on a 404 for a branch
    that does not exist.

    *Direction of the compare (verified against the live API).* GitHub's
    `ahead_by` / `behind_by` are relative to the compare's HEAD: for
    `compare/<branch>...<base_sha>` the `behind_by` is the number of commits the
    branch has that the base lacks — the lag of the PR base behind the branch.
    The reversed `compare/<base_sha>...<branch>` answers `behind_by == 0`
    whenever the base is an ancestor of the branch (observed: `parent...head`
    -> `ahead_by=1, behind_by=0`; `head...parent` -> `behind_by=1`), so reading
    `behind_by` from that direction would leave this gate silently dead in
    exactly the L14688 shape. The endpoint used below is therefore
    `compare/<base>...<base_sha>` and `behind_by` is the lag.

    *What is required.* When `behind_by == 0` (base is the target branch, or
    that branch has not moved since the base) -> no declaration needed. When
    `behind_by >= 1` the PR body must carry at least one prose line
    `merged-check: <reason>`, parsed by the same :func:`_gate_entry_re` family
    as `comment-gate-waiver:` / `body-gate-waiver:` (fenced and indented lines are
    templates, not declarations; each line is single-line by construction, and
    the reason must be non-empty — no wording is prescribed, though the command
    and tree are the natural content). The FIRST prose declaration is the one
    used; fenced blocks and indented mentions anywhere in the body are ignored
    rather than treated as malformed declarations (review 450 S2-3). A missing
    or empty declaration refuses with the lag count; an API failure or a
    response without an integer `behind_by` refuses blind (fail-closed) so an
    unread compare cannot read as "base is current". A non-2xx HTTP answer
    carries `API_REFUSED` so the caller retries a jittering API (a 404 Not
    Found is the `--base` configuration error and says so instead).
    """
    if not base_sha:
        # Same inert lane as the lock-dual gate: a fixture payload (or an API
        # that stopped sending base.sha) has no base to compare, so there is no
        # lag to judge. Said out loud so it never reads as "base is current".
        print(f"⏭️  {MERGED_CHECK_CATEGORY}: the PR payload carries no base commit SHA — no base-vs-{base} compare to judge on #{pr}, nothing checked")
        return []

    status, payload, stderr = gh_api(f"repos/{repo}/compare/{base}...{base_sha}", runner = runner)

    if status != 200:
        if (status == 404) and ("Not Found" in json.dumps(payload)):
            return [f"{MERGED_CHECK_CATEGORY}: the GitHub compare API answered 404 Not Found comparing {base} with the PR base {base_sha[:12]} — the comparison branch {base!r} does not exist in this repository (or the base commit is unknown); check --base — refusing blind rather than assuming the base is current"]

        return [f"{MERGED_CHECK_CATEGORY}: cannot compare the PR base {base_sha[:12]} against {base} through the GitHub API ({_failure_detail(status, payload, stderr)}) [API_REFUSED] — refusing blind rather than assuming the base is current"]

    behind_by = payload.get("behind_by") if isinstance(payload, dict) else None

    if isinstance(behind_by, bool) or not isinstance(behind_by, int):
        shown = json.dumps(payload)[:120] if isinstance(payload, dict) else repr(payload)[:120]
        return [f"{MERGED_CHECK_CATEGORY}: the GitHub compare API answer for the base-vs-{base} lag carried no integer behind_by ({shown}) — refusing blind rather than assuming the base is current (0 would disable this gate)"]

    if behind_by == 0:
        print(f"⏭️  {MERGED_CHECK_CATEGORY}: the PR base {base_sha[:12]} is not behind {base} (behind_by=0) — no merged-check declaration required on #{pr}")
        return []

    declaration = merged_check_declaration(body)
    behind = f"the PR base is {behind_by} commit(s) behind {base}"

    if declaration is None:
        return [f"{MERGED_CHECK_CATEGORY}: {behind} and the body carries no 'merged-check:' entry — merge-tree clean is not compile evidence (L14688); compile the head merged onto current {base} and record it"]

    entry, reason = declaration

    if _visible_len(reason) == 0:
        return [f"{MERGED_CHECK_CATEGORY}: {behind} and the body's 'merged-check:' entry is empty ({entry!r}) — merge-tree clean is not compile evidence (L14688); compile the head merged onto current {base} and record it"]

    print(f"ℹ️ {MERGED_CHECK_CATEGORY}: {behind} (head {head_sha[:12]}); body declares {entry!r} — {reason}")
    return []

def _needs_file_text(path: str) -> bool:
    """True when judging ``path`` requires the file's text, not just the hunk.

    Only PYTHON comments can span hunk boundaries (a docstring continuation has
    no marker of its own), which is the one reason the scanner needs the whole
    file. The test is case-insensitive and covers ``.pyi``: a Windows checkout
    can spell ``.PY``, and a stub file is parsed by the same state machine, so a
    case-sensitive ``.endswith('.py')`` would silently skip the head refusal for
    exactly those inputs. A ``.py`` DIRECTORY in the path is not a module and is
    excluded by looking at the final segment only.
    """
    suffix = path.replace("\\", "/").rsplit("/", 1)[-1].lower()

    return suffix.endswith(".py") or suffix.endswith(".pyi")

def _git_toplevel(candidate: Path) -> str | None:
    """The repository root ``candidate`` lives in, or ``None`` if it is not one.

    A machine without git on ``PATH`` is an environment problem, not a
    repository that happens to lack a commit — that case raises, and the
    resolver's caller turns it into the refusal naming the environment.
    """

    try:
        probe = subprocess.run(["git", "-C", str(candidate), "rev-parse", "--show-toplevel"], capture_output = True, check = False, text = True, encoding = "utf-8", errors = "replace")
    except FileNotFoundError:
        # git missing from PATH — raise the precise type so the resolver's
        # environment-refusal keeps saying "not found on PATH" (round 8).
        raise

    if probe.returncode != 0:
        return None

    # Normalise the separator: git on Windows prints the toplevel with forward
    # slashes (`C:/x/y`), and every caller that compares this against a
    # `Path.resolve()` — the comment gate's root, the repo-hint resolver's
    # tests — sees a mismatch on that platform alone. `Path(...).resolve()` gives
    # the platform's own form and leaves a POSIX path untouched.
    return str(Path((probe.stdout or "").strip()).resolve())

def _comment_gate_root(head: str, *, required: bool, branch: str = "", repo_hint: str = "") -> tuple[str | None, list[str]]:
    """The checkout the comment gate reads file text from; ``(root, problems)``.

    The scanner needs the NEW-side file text to compute a Python file's
    docstring state (a hunk shows only the changed lines), and that text has to
    be the one the PR's ``head`` names.

    ``CELESTIA_ARTIFACT_ROOT`` is deliberately NOT consulted. It has one owner —
    :func:`artifact_drift_problems` — and it names a *hikari-shaped tree*
    (anything with ``packages/wasm``), which is not necessarily a git checkout:
    its own tests point it at a plain directory. Reading it here made the two
    gates disagree about the same variable, and an operator who set it for the
    artifact gate would have been silently affecting this one.

    The checkout is resolved from the ``--repo`` hint FIRST: the workspace keeps
    one checkout per repository under :data:`_WORKSPACE_ROOT`, so
    ``celestia-island/tairitsu`` names ``_WORKSPACE_ROOT/tairitsu`` directly. This
    is what lets an operator run the gate from the workspace root — a place that
    is not a repository at all — instead of having to ``cd`` into the target
    checkout first (running it from the wrong directory used to refuse every
    Python-bearing PR with "no git checkout here"). When the hint names nothing,
    or names a path that is not a checkout, the caller's cwd is probed exactly as
    before (git walks up by itself, so a caller in a subdirectory still resolves).

    The env override is a TRUSTED-OPERATOR channel, deliberately unlike
    ``CELESTIA_ARTIFACT_ROOT`` (which this resolver refuses to consult — see
    below): pointing ``CELESTIA_WORKSPACE_ROOT`` at a hostile tree does not let
    an attacker forge a verdict, because the PR head is content-addressed — a
    checkout either contains that exact commit (in which case every ``git show``
    reads the true object, immune to a tampered working tree) or it does not
    (in which case the resolver refuses). A hostile tree CAN however decide
    whether the gate runs at all, and ``refs/replace/<head>`` in it would
    substitute the reviewed content — both are operator-level powers, in the
    same trust class as the credentials that clone the checkout in the first
    place. A repository that does not contain ``head`` CANNOT stand in: its file
    text is another commit's, which would erase every "state unknowable" refusal
    and leave the gate green on files it never read.

    A checkout that simply has not fetched this PR is a NORMAL state, not an
    operator error: the merge gate's own checkout is a CI clone, and several
    repositories in this family narrow ``remote.origin.fetch`` to the trunk, so
    a plain ``git fetch origin`` never brings a pull-request branch. The
    resolver therefore FETCHES the head itself before refusing — by branch name
    when the payload gave one (``refs/heads/<branch>`` is the refspec GitHub
    always allows), by SHA otherwise. Only when that fails does it refuse, and
    the message then states the refspec and the exact command to run.

    ``required`` says whether the diff holds a file whose state needs the text
    (only a Python TEST path can: a JS/TS comment cannot span hunk boundaries).
    Without it a missing head is not an error for this gate.
    """

    candidates: list[Path] = []

    name = repo_hint.rsplit("/", 1)[-1].strip()

    if name:
        candidates.append(_WORKSPACE_ROOT / name)

    candidates.append(Path.cwd())

    root = None

    for candidate in candidates:
        try:
            probe = _git_toplevel(candidate)
        except EnvironmentError as error:
            # git missing from PATH is an environment problem, not a repository
            # that happens to lack a commit — the refusal names the environment
            # (round 8's S1: it must not blame the checkout or its refspec).
            # EnvironmentError IS OSError's alias, so a PermissionError on the
            # candidate lands here too; name the underlying error rather than
            # claiming "not found on PATH" when that is not what happened.
            # FileNotFoundError keeps the round-8 wording exactly; any other
            # OSError (a PermissionError on the candidate, say) names itself.
            detail = "not found on PATH" if isinstance(error, FileNotFoundError) else str(error)

            if required:
                return None, [f"{COMMENT_GATE_CATEGORY}: git could not be run here ({detail}), so this diff's file text cannot be read — refusing rather than certifying a docstring state it never read"]

            return None, []

        if probe is None:
            continue

        root = probe

        if root:
            break

    if not root:
        looked = f"(tried {repo_hint} under {_WORKSPACE_ROOT} and the cwd)" if name else "(cwd is not inside a repository)"

        if required:
            message = f"{COMMENT_GATE_CATEGORY}: cannot read the file text — no git checkout here {looked} — the docstring state behind this diff is unknowable, refusing rather than guessing"
            return None, [message]

        return None, []

    if not head:
        return root, []

    has_head, reason = _checkout_has(root, head)

    if has_head:
        return root, []

    fetched, why = _fetch_head(root, head, branch)

    if fetched:
        return root, []

    if not required:
        return None, []

    return None, [f"{COMMENT_GATE_CATEGORY}: cannot judge this diff's file text — {reason} and {why}. Refusing rather than judging another commit's. {_advice(root, head, branch)}"]

def _advice(root: str, head: str, branch: str) -> str:
    """What the reader can DO about a missing head.

    Branches on what is actually true of this checkout: a repository with no
    ``origin`` cannot be fetched at all, and a default (unset or wildcard)
    refspec already brings every branch — telling that reader to run a fetch
    would be advice that does nothing.
    """

    waiver = "or waive the gate explicitly with the comment-gate waiver entry in the body"

    if _has_remote(root):
        refspec = _remote_refspec(root)

        if _refspec_brings_branches(refspec):
            return f"This checkout fetches all branches (`remote.origin.fetch={refspec}`), so `git fetch origin` should bring it — the fetch failed for another reason (network, credentials). Re-run it, {waiver}"

        return f"This checkout's refspec is `{refspec}`, so a plain `git fetch origin` does not bring a PR branch; run `{_fetch_command(head, branch)}`, {waiver}"

    return f"This checkout has no `origin` remote, so nothing can be fetched; add one and re-run, {waiver}"

def _has_remote(root: str) -> bool:
    """True when ``root`` has an ``origin`` remote."""

    try:
        probe = subprocess.run(["git", "-C", root, "remote"], capture_output = True, check = False, text = True, encoding = "utf-8", errors = "replace")
    except (OSError, ValueError):
        return False

    return "origin" in (probe.stdout or "").split()

def _checkout_has(root: str, head: str) -> tuple[bool, str]:
    """Whether ``root`` holds ``head``, and why not when it does not.

    The second element is a REASON, not a boolean negation: "git could not be
    run at all" and "this commit is not in the checkout" lead to completely
    different advice, and folding them together produced a refusal that blamed
    the repository, its refspec and a `git fetch` command for a machine where
    git is not even installed.

    ``ValueError`` is caught with ``OSError`` because ``subprocess`` raises it —
    not ``OSError`` — for an argument carrying a NUL, and the head arrives from
    an API payload. A resolver must not raise on a string it was handed.
    """

    try:
        probe = subprocess.run(["git", "-C", root, "cat-file", "-e", f"{head}^{{commit}}"], capture_output = True, check = False)
    except FileNotFoundError:
        return False, "git could not be run here (not found on PATH)"
    except OSError as exc:
        return False, f"git could not be run here ({exc})"
    except ValueError:
        return False, "the PR head is not a name git can be asked about (it carries a NUL byte)"

    if probe.returncode == 0:
        return True, ""

    return False, "this checkout does not contain that commit"

def _fetch_head(root: str, head: str, branch: str) -> tuple[bool, str]:
    """Try to MAKE the checkout contain ``head``; ``(got_it, why_not)``.

    Branch first: ``git fetch origin refs/heads/<branch>`` is always allowed,
    while fetching by SHA needs ``uploadpack.allowReachableSHA1InWant`` on the
    server, which is not guaranteed. A fetch that fails for lack of network is
    not an error to report as a bug — the caller's advice says what to run.
    """

    wants: list[list[str]] = []

    if branch:
        wants.append(["fetch", "--no-tags", "origin", f"refs/heads/{branch}"])

    if re.fullmatch(r"[0-9a-fA-F]{7,40}", head):
        wants.append(["fetch", "--no-tags", "origin", head])

    if not wants:
        return False, "the PR head is not a name a fetch could ask for"

    if not _has_remote(root):
        return False, "there is no `origin` remote to fetch from"

    tried: list[str] = []

    for argv in wants:
        try:
            probe = subprocess.run(["git", "-C", root, *argv], capture_output = True, check = False)
        except (OSError, ValueError) as exc:
            return False, f"git could not run the fetch ({exc})"

        if probe.returncode != 0:
            tried.append(f"`git {' '.join(argv)}` failed")

            continue

        if _checkout_has(root, head)[0]:
            return True, ""

        tried.append(f"`git {' '.join(argv)}` did not bring the commit")

    return False, "fetching it did not work (" + "; ".join(tried) + ")"

def _remote_refspec(root: str) -> str:
    """EVERY ``remote.origin.fetch`` entry, newline-joined, as the message shows it.

    ``--get-all``, not ``--get``: the setting is multi-valued (git accepts one
    refspec per ``git config`` entry) and ``--get`` returns only the LAST one. A
    checkout configured with two narrow refspecs would then be judged on
    whichever happened to be written last — and a single narrow entry followed by
    a wildcard one would read as "fetches everything" when it does not.
    """

    try:
        probe = subprocess.run(["git", "-C", root, "config", "--get-all", "remote.origin.fetch"], capture_output = True, check = False, text = True, encoding = "utf-8", errors = "replace")
    except (OSError, ValueError):
        return "unknown"

    entries = [line.strip() for line in (probe.stdout or "").splitlines() if line.strip()]

    return "\n".join(entries) or "unset"

def _refspec_brings_branches(refspec: str) -> bool:
    """True when these refspecs together fetch EVERY branch.

    ``remote.origin.fetch`` is a multi-valued setting: git accepts one refspec
    per ``git config`` entry, so the caller reads them all (``--get-all``) and
    joins them with newlines. Each line is ``[+]<src>[:<dst>]``.

    The judgement is on the SOURCE side and by equality. A substring test for
    ``refs/heads/*`` reads a legitimate narrow pattern such as
    ``refs/heads/*-release:refs/remotes/origin/*-release`` as the full wildcard,
    and the advice then says "this fetch brings every branch, the failure must
    be something else" for a checkout that plainly does not — suppressing the one
    command that would have fixed it.

    A wildcard DESTINATION paired with a narrow source (``master:…/origin/*``)
    needs no mention: **git rejects it outright** ("invalid refspec"), since a
    wildcard refspec must carry the wildcard on both sides — required since
    2008 (git ``b2a5627``), so no build in use can produce that config.

    An unset entry, and "we could not read the config", both mean "no narrowing
    evidence": git's default is the full wildcard, so the advice must not claim
    a plain fetch is insufficient.
    """

    if (refspec or "").strip() in ("", "unset", "unknown"):
        return True

    entries = [entry.strip() for entry in refspec.splitlines() if entry.strip()]

    if not entries:
        return True

    # ANY wildcard source is enough: multiple refspecs fetch independently, so
    # one of them covering every branch means every branch comes down.
    return any(entry.removeprefix("+").split(":", 1)[0] == "refs/heads/*" for entry in entries)

def _fetch_command(head: str, branch: str) -> str:
    """The command that would make this checkout able to judge the PR.

    ``shlex.quote`` rather than ``repr``: this string is MEANT to be pasted into
    a shell, and ``refs/heads/'feature/x'`` survives a shell but not a
    ``git fetch`` argument.
    """

    return f"git fetch origin refs/heads/{shlex.quote(branch)}" if branch else f"git fetch origin {shlex.quote(head)}"

def _diff_paths(diff_text: str) -> list[str]:
    """The new-side paths a unified diff touches, in either git spelling.

    This function's answer is what decides whether the comment gate runs: the
    caller reads an empty list as "this PR touches no test file" and skips the
    whole gate. So it reads the SAME file list the scanner does — the scanner's
    own iter_diff_files, which takes the unambiguous --- a/<old> / +++ b/<new>
    lines as the authority and falls back to the diff --git split only when
    they are absent. Three rounds of #398 each found a header shape a
    diff --git-only parser got wrong (quoted non-ASCII, a space, and a rename
    into a path containing " b/"), and every one of them skipped the gate here
    where master ran it.
    """
    # py-style-ok: no-block-imports: forwarded lazily, same contract as the other gates.
    from celestia_devtools.lint.comment_gate import iter_diff_files

    paths: list[str] = []

    for _old, new in iter_diff_files(diff_text):
        if (new is not None) and (new not in paths):
            paths.append(new)

    return paths

ARTIFACT_GATE_CATEGORY = "artifact-drift"

def artifact_drift_problems(repo: str, pr: int, *, runner = None) -> list[str]:
    """WIT contract vs generated bindings, for a PR that touches either root.

    The comparison itself lives in :mod:`celestia_devtools.lint.artifact_drift`;
    this function owns the reachability question the design names: the gate is
    only meaningful for a PR that changes a WIT contract or the generated
    bindings, so a PR touching neither is a LOUD SKIP rather than a green line
    that certifies nothing.

    The bindings are regenerated by the build, not committed by hand, so this
    never shells out: it reads the checkout the merge is happening in. That is
    the same checkout the reviewer just ran, and a regenerated tree is a
    different diff (the regenerated files show up in the PR) — so a PASS here
    means the tree the merge will produce is consistent.
    """
    # py-style-ok: no-block-imports: lazy, same contract as the comment gate below.
    from celestia_devtools.lint import artifact_drift

    manifest, problems = _pr_file_list(repo, pr, runner = runner)

    if manifest is None:
        return problems

    relevant = artifact_drift.relevant_paths(manifest)

    if not relevant:
        # The reach is HIKARI-SHAPED (packages/wasm/<component>/wit + packages/vue/src/wasm).
        # Saying "no WIT changes" when a tairitsu-shaped PR changed six .wit files
        # elsewhere is a lie a reader could act on (tairitsu #265 round-9 seam S3).
        # Name the surface the gate actually judges, and say the skip is not a
        # verdict on anything outside it.
        surface = artifact_drift.RELEVANT_SURFACE
        message = f"⏭️  {ARTIFACT_GATE_CATEGORY}: no hikari-shaped WIT / wasm-binding change ({surface}) in #{pr} — nothing judged; this skip says nothing about WIT under any other layout"
        print(message)
        return []

    root, root_problems = _artifact_root()

    if root is None:
        return root_problems

    result = artifact_drift.check_repo(root)

    return [f"{ARTIFACT_GATE_CATEGORY}: {item.render()}" for item in result.findings] + [f"{ARTIFACT_GATE_CATEGORY}: {item}" for item in result.problems]

def _artifact_root() -> tuple[str | None, list[str]]:
    """The checkout to compare against; ``(root, problems)``.

    An explicit ``CELESTIA_ARTIFACT_ROOT`` is honoured or REFUSED — never
    silently replaced by a different tree. Round 2 of this PR found the earlier
    fallthrough: a typo'd override quietly resolved to ``/mnt/codespace/hikari``
    and the gate then judged a tree the operator had not named. That is the
    silent fallback the workspace rules forbid.
    """
    # py-style-ok: no-block-imports: kept lazy with the other gate imports in this file
    import os

    explicit = os.environ.get("CELESTIA_ARTIFACT_ROOT")

    if explicit:
        if (Path(explicit) / "packages" / "wasm").is_dir():
            return explicit, []

        return None, [f"{ARTIFACT_GATE_CATEGORY}: CELESTIA_ARTIFACT_ROOT={explicit!r} has no packages/wasm — refusing rather than judging a tree the caller did not name"]

    # The cwd is the checkout the merge is happening in — a defensible default.
    # The workspace hikari path is NOT: it is a different repository, and using
    # it would judge a tree nobody named (round 3 of this PR found the earlier
    # fallthrough still doing exactly that on this branch).
    if (Path.cwd() / "packages" / "wasm").is_dir():
        return str(Path.cwd()), []

    return None, [f"{ARTIFACT_GATE_CATEGORY}: no packages/wasm in {Path.cwd()} — this is not a hikari checkout; set CELESTIA_ARTIFACT_ROOT to the tree the merge should be judged against (refusing blind rather than judging a tree nobody named)"]

def _pr_file_list(repo: str, pr: int, *, runner = None, include_previous: bool = False) -> tuple[list[str] | None, list[str]]:
    """Every path the PR touches, paginated; ``(paths, problems)``.

    ``include_previous`` adds the OLD name of every move (a rename, or a
    `changed` entry carrying `previous_filename` — a copy does not move its
    origin and is left out), because a move is a change to BOTH trees it
    touches: the snapshot gate has to see a source
    moved OUT of its globs (``packages/webui/src/App.tsx`` → ``docs/App.tsx``
    presents only the new name otherwise, and the artifact could go stale
    silently — the one direction the plain list is blind to). Renames INTO the
    globs are visible either way; the other three gates read the new names
    only, which is what their rules are about.
    """
    paths: list[str] = []
    page = 1

    while True:
        status, payload, stderr = gh_api(f"repos/{repo}/pulls/{pr}/files?per_page=100&page={page}", runner = runner)

        if status != 200:
            return None, [f"{ARTIFACT_GATE_CATEGORY}: cannot read the PR file list ({_failure_detail(status, payload, stderr)}) — refusing blind"]

        # `gh_api` wraps a top-level JSON array as {"_raw": [...]}; a bare list
        # is accepted too so a stub need not mimic that.
        files = payload if isinstance(payload, list) else payload.get("_raw")

        if not isinstance(files, list) or not files:
            if files is None:
                return None, [f"{ARTIFACT_GATE_CATEGORY}: the PR file list is not a list — refusing blind"]

            break

        for entry in files:
            if not isinstance(entry, dict):
                continue

            paths.append(str(entry.get("filename") or ""))

            if include_previous:
                previous = entry.get("previous_filename")

                # Every status that carries a `previous_filename` — `renamed`,
                # and `changed`, which is the pull-files endpoint's bucket for a
                # change it could not classify (a truncated diff reports
                # `changed`) — moved the old path OUT of the tree. A COPY is the
                # one that did not: it leaves its origin in place, so counting
                # that origin would call an untouched source changed.
                # MUT:rename-origin-dropped — reading only `filename` turns the
                # rename-out test green; MUT:copy-origin-counted — dropping the
                # copy exception reds the copied-entry test.
                moved = entry.get("status") != "copied"

                if moved and isinstance(previous, str) and previous and (previous != entry.get("filename")):
                    paths.append(previous)

        if len(files) < 100:
            break

        page += 1

    if not paths:
        return None, [f"{ARTIFACT_GATE_CATEGORY}: the PR carries no file entries — refusing blind"]

    return paths, []

LOCKFILE_GATE_CATEGORY = "lockfile-gate"
#: The two files the same-day-pin rule is written across: the lockfile that
#: carries the resolved ``@celestia-island/*`` versions, and the workspace file
#: that carries the release window and its exemption list.
LOCKFILE_GATE_FILES = ("pnpm-lock.yaml",)
LOCKFILE_GATE_WORKSPACE = "pnpm-workspace.yaml"

def lockfile_pin_problems(repo: str, pr: int, *, runner = None, head: str = "", branch: str = "", window_minutes: int | None = None) -> list[str]:
    """Same-day ``@celestia-island/*`` pickups in this PR's HEAD that carry no pin.

    *Why this gate exists (L14394):* on 2026-12-04 three consecutive chest
    commits piled onto a ``pnpm-lock.yaml`` that was already known-red — the
    repo HAD a same-day-pin check, but it ran only from a ``push: master``
    workflow, so the author never saw the signal before merging and the build
    engine died for ~60 ticks. The rule was never missing; it was not on the
    author's path. This is that path.

    The scan itself lives in :mod:`celestia_devtools.lint.same_day_pins` (one
    implementation, also driven by ``celestia-devtools same-day-pins`` and by
    chest's workflow shim); this function owns the reachability question:

    * a PR that touches no ``pnpm-lock.yaml`` is a LOUD SKIP — nothing can have
      moved, and a silent pass would make the green line mean nothing;
    * a head without ``pnpm-workspace.yaml`` (no ``minimumReleaseAge``) carries
      no release-age gate at all, so there is nothing to violate — also a loud
      skip, never a red for a repository that never opted in;
    * **both files come from the PR HEAD, never from the working tree.** R2's
      S0: the first cut read the checkout on disk, so a checkout parked on an
      earlier commit answered "all pinned" for a head whose lockfile had rolled
      to an unpinned release — the green line described a tree nobody reviewed.
      The main checkout sitting on trunk is the normal state of a merge, so
      that was not an edge case, it was the default. The snapshot is read with
      ``git show <head>:<path>`` (the checkout must CONTAIN the head, which
      :func:`_comment_gate_root` proves) and handed to the scanner through its
      ``read`` parameter; the working tree is not consulted at all.

    A checkout that cannot prove it holds the PR head is REFUSED, because
    judging another commit's file is the one failure mode this gate cannot
    survive (and now there is nothing to fall back to: the disk is not the
    answer either).
    """
    # py-style-ok: no-block-imports: lazy, the same contract as the other gates.
    from celestia_devtools.lint import same_day_pins

    problems: list[str] = []

    if head:
        paths, listing_problems = _pr_file_list(repo, pr, runner = runner)

        if paths is None:
            return listing_problems

        if not any(path in LOCKFILE_GATE_FILES for path in paths):
            print(f"⏭️  {LOCKFILE_GATE_CATEGORY}: #{pr} touches no {LOCKFILE_GATE_FILES[0]} — nothing can have moved")
            return []

    root, root_problems = _comment_gate_root(head, required = True, branch = branch, repo_hint = repo)

    if root_problems:
        # The relabelled refusal keeps the comment-gate advice tail naming the
        # comment-gate waiver entry, but only a lockfile-gate waiver releases a
        # lockfile-gate refusal (round 21, S2): swap the tail along with the
        # category so the named exit is takeable in this lane.
        relabelled = []

        for problem in root_problems:
            fixed = problem.replace(f"{COMMENT_GATE_CATEGORY}:", f"{LOCKFILE_GATE_CATEGORY}:", 1)
            fixed = fixed.replace("the comment-gate waiver entry in the body", f"the {LOCKFILE_GATE_CATEGORY} waiver entry in the body")
            relabelled.append(fixed)

        return relabelled

    if root is None:
        return [f"{LOCKFILE_GATE_CATEGORY}: cannot resolve a checkout that contains this PR's head — refusing rather than certifying a pin list taken from a tree nobody reviewed"]

    # Is there a release-age gate AT THE HEAD? A head that carries no
    # `pnpm-workspace.yaml` has nothing to violate — a loud skip, said here
    # rather than as a scanner error, because it is a fact about the repo.
    try:
        if not _head_blob(root, head, LOCKFILE_GATE_WORKSPACE, absent_is_empty = True).strip():
            print(f"⏭️  {LOCKFILE_GATE_CATEGORY}: the PR head carries no {LOCKFILE_GATE_WORKSPACE} — this tree has no release-age gate, nothing to pin")
            return []
    except OSError as exc:
        return [f"{LOCKFILE_GATE_CATEGORY}: cannot read the PR head's {LOCKFILE_GATE_WORKSPACE} ({exc}) — refusing rather than certifying a pin list taken from a tree nobody reviewed"]

    out = same_day_pins.run(Path(root), window_minutes = window_minutes, read = lambda name: _head_blob(root, head, name), emit = lambda line: print(f"   {line}"))

    if out.ok == 0:
        for line in out.lines:
            if line.startswith("ok:"):
                print(f"✅ {LOCKFILE_GATE_CATEGORY}: {line.removeprefix('ok: ').strip()}")

        return []

    if out.ok == 1:
        problems.extend(f"{LOCKFILE_GATE_CATEGORY}: same-day pickup without an exact pin — {pin} [MISSING PIN]" for pin in out.missing)
        # The copy-pasteable fix, quoted from the scanner's own list so the two
        # can never drift: one `add to minimumReleaseAgeExclude: - "<pin>"`
        # line per missing pin, exactly the shape the workspace file takes.
        problems.extend(f'{LOCKFILE_GATE_CATEGORY}: fix — add to minimumReleaseAgeExclude: - "{pin}"' for pin in out.missing)

        return problems

    # Any other code is "the check could not speak to the registry". Say WHICH
    # packages went unjudged: the WARN lines lead the report, but the verdict
    # is the scanner's `FAIL:` line, and a reviewer needs the names to tell a
    # dead mirror from an unpublished package (chest #2942 R2: with the
    # post-merge workflow gone this gate is the only net).
    refusal = [line for line in out.lines if line.startswith("FAIL: cannot certify pins")]

    if refusal:
        return [f"{LOCKFILE_GATE_CATEGORY}: {refusal[0].removeprefix('FAIL: ')}"]

    return [f"{LOCKFILE_GATE_CATEGORY}: the pin check could not run — " + "; ".join(out.lines[:3])]

#: The manifest the snapshot gate reads — at the BASE commit of the PR, which is
#: what makes the gate structural (see :func:`snapshot_gate_verdict`).
SNAPSHOT_MANIFEST = "derived-artifacts.toml"

def snapshot_gate_verdict(repo: str, pr: int, base_sha: str, *, runner = None, manifest: str | None = None, paths: list[str] | None = None) -> tuple[list[str], list[str]]:
    """``(stale, structural)`` — the two shapes the merge lane treats differently.

    A STALE ARTIFACT is what the PR-body entry locks into: a manifest that
    parsed, a PR whose sources moved, an output that did not. Everything else
    — a manifest the gate could not read, a manifest that did not validate, a
    file list it could not read — means the gate judged NOTHING, and the entry
    must not reach it.

    The split is the library's own verdict (``EXIT_REFUSED`` vs ``EXIT_USAGE``),
    never a prefix of the rendered text: batch 3 found that a malformed glob
    renders as ``artifact "console": sources glob …`` and a text split read it
    as stale, so a broken manifest became waivable. MUT:verdict-by-exit —
    classifying by the rendered prefix again lets that case through.

    Stale committed snapshots this PR would land: sources moved, artifact did not.

    *Why this gate exists (L14500):* arona #644 changed
    ``packages/webui/src/App.tsx`` + ``host.ts`` and did not rebuild
    ``crates/arona-ui-assets/dist`` — the bundle the engine embeds — so
    ``master``'s console kept the old sign-out while every gate stayed green.
    arona HAD ``scripts/check_ui_assets_fresh.py``; it was author-run, so
    nobody ran it. This is the machine check.

    *Both inputs come from GitHub, so the gate works on any machine.*

    * the changed paths are the same paginated ``/pulls/<n>/files`` list the
      artifact and lockfile gates read (renames and deletions are in it, and
      both count: a rebuild has to follow them);
    * the manifest is ``derived-artifacts.toml`` **at the PR's BASE commit**
      (``?ref=<base.sha>``). Reading it at the base is the whole structure: a
      head-side read would let a PR delete or narrow the entry it is judged by
      and merge green. Only a reviewed change to the manifest itself —
      reviewed, because it lands in a diff and applies to the PRs after it —
      can move the rule.

    Three answers, and the third is loud: a base with no manifest is an INERT
    skip (``no derived-artifacts.toml at the base …``), a manifest that cannot
    be read or does not validate REFUSES with this gate's category (never a
    silent pass), and a stale artifact refuses by name with the count and the
    expected output. A ``404`` is the one error that means "not there"; every
    other status refuses, because an unreadable manifest is not an absent one.
    """
    # py-style-ok: no-block-imports: lazy, the same contract as the other gates.
    from celestia_devtools.lint import derived_artifacts

    if paths is None:
        listed, listing_problems = _pr_file_list(repo, pr, runner = runner, include_previous = True)

        if listed is None:
            return [], [problem.replace(ARTIFACT_GATE_CATEGORY, SNAPSHOT_GATE_CATEGORY, 1) for problem in listing_problems]

        paths = listed

    if manifest is None:
        if not base_sha:
            # No `base.sha` in the payload: the base commit is unknowable, so
            # there is no manifest to read and no PR to judge. Inert, and said
            # out loud — a fixture payload (or an API that stopped sending the
            # field) must not turn every merge in the family red.
            print(f"⏭️  {SNAPSHOT_GATE_CATEGORY}: the PR payload carries no base commit SHA — no manifest to read, nothing judged")
            return [], []

        # `raw=True`: the body IS the file. Without it `gh_api` would
        # `json.loads` a TOML text into `{}` — "no manifest", a skip — which
        # is the silent green this gate exists to delete.
        status, payload, stderr = gh_api(f"repos/{repo}/contents/{SNAPSHOT_MANIFEST}?ref={base_sha}", runner = runner, accept = "application/vnd.github.raw", raw = True)

        if status == 404:
            print(f"⏭️  {SNAPSHOT_GATE_CATEGORY}: no {SNAPSHOT_MANIFEST} at the base of #{pr} — nothing to judge")
            return [], []

        if status != 200:
            return [], [f"{SNAPSHOT_GATE_CATEGORY}: cannot read {SNAPSHOT_MANIFEST} at the base of #{pr} ({_failure_detail(status, payload, stderr)}) — refusing blind"]

        # With `raw=True` the text arrives verbatim under `_raw`.
        if not isinstance(manifest, str):
            manifest = (payload or {}).get("_raw") if isinstance(payload, dict) else payload

        if (not isinstance(manifest, str)) or (not manifest.strip()):
            return [], [f"{SNAPSHOT_GATE_CATEGORY}: {SNAPSHOT_MANIFEST} at the base of #{pr} came back empty — refusing rather than judging a manifest nobody read"]

    out = derived_artifacts.check(manifest, paths, label = SNAPSHOT_MANIFEST)

    for note in derived_artifacts.notes(manifest, paths):
        print(f"ℹ️ {SNAPSHOT_GATE_CATEGORY}: {note}")

    if out.ok == derived_artifacts.EXIT_OK:
        # The count is the artifacts this PR touches, so a green line never
        # certifies an entry the PR never went near.
        # MUT:judged-counts-all — the whole-manifest count makes this line lie.
        if out.judged:
            print(f"✅ {SNAPSHOT_GATE_CATEGORY}: {out.judged} committed artifact(s) consistent with {len(paths)} changed path(s)")
        else:
            print(f"✅ {SNAPSHOT_GATE_CATEGORY}: no declared artifact relates to the {len(paths)} changed path(s) — nothing to judge")

        return [], []

    # A stale-artifact line already names the artifact; the library prefixes it
    # with the manifest filename for its CLI, and the merge log drops that
    # prefix so the refusal reads as one sentence. A MANIFEST problem keeps it
    # — there the filename is what tells a reader which file to open.
    prefix = f"{SNAPSHOT_MANIFEST}: artifact "
    rendered: list[str] = []

    for problem in out.problems:
        if problem.startswith(prefix):
            rendered.append(f"{SNAPSHOT_GATE_CATEGORY}: artifact {problem.removeprefix(prefix)}")
        else:
            rendered.append(f"{SNAPSHOT_GATE_CATEGORY}: {problem}")

    # The library's verdict is the discriminator: REFUSED means it parsed a
    # manifest and found a stale artifact (the one waivable shape); USAGE means
    # it judged nothing, and those lines are structural whatever they say.
    if out.ok == derived_artifacts.EXIT_REFUSED:
        return rendered, []

    return [], rendered

def _head_blob(root: str, head: str, name: str, *, absent_is_empty: bool = False) -> str:
    """The PR head's copy of *root*'s ``name``, straight out of git.

    ``git show <head>:<name>`` reads the COMMITTED object, so an uncommitted or
    stale working tree cannot answer for it. A path the head does not carry is
    an empty string: for the workspace file that means "no release-age gate"
    (reported as a loud skip) and for the lockfile "no resolutions" (reported
    in the ``ok: 0 celestia entries`` summary), never an exception.
    """
    # An empty head means "whatever HEAD is" — the only caller that passes one
    # is a caller without a payload (the workspace canary against a fixture
    # repository). Naming it explicitly keeps `git cat-file -e ^{commit}` from
    # being handed an empty object name.
    head = head or "HEAD"

    # Prove the COMMIT exists first. Without this, `git show <bad>:<path>`
    # fails for two unrelated reasons and the messages overlap: a path the head
    # does not carry says "does not exist in <sha>", while a file that IS on
    # disk but not in the (missing) commit says "exists on disk, but not in".
    # Keying the skip on the first substring therefore turned a missing OBJECT
    # into a loud skip in one shape — direction-safe, but a SKIP where a
    # REFUSAL belongs (R3 S3-a). The probe makes the two cases distinct.
    try:
        known = subprocess.run(["git", "-C", root, "cat-file", "-e", f"{head}^{{commit}}"], capture_output = True, text = True, encoding = "utf-8", errors = "replace", check = False)
        probe = subprocess.run(["git", "-C", root, "show", f"{head}:{name}"], capture_output = True, text = True, encoding = "utf-8", errors = "replace", check = False)
    except (OSError, ValueError) as exc:
        raise OSError(f"git could not read {name} at {head[:12]}: {exc}") from exc

    if known.returncode != 0:
        raise OSError(f"{head[:12]} is not a commit this checkout has ({' '.join((known.stderr or '').split())[:160]})")

    if probe.returncode != 0:
        # Now a failure can only mean "this path is not in that commit" — the
        # one case the caller may quiet (a head that never committed the file).
        if absent_is_empty:
            return ""

        raise OSError(f"{head[:12]} does not carry {name} ({' '.join((probe.stderr or '').split())[:160]})")

    return probe.stdout

def snapshot_waiver(body: str) -> tuple[comment_grant | None, list[str]]:
    """Read the PR-body snapshot-gate exception; ``(grant, problems)``.

    Same contract as the other four — one entry, a real reason, prose only,
    under a token of its own — with one difference that is the point of this
    gate: the reason has to say WHY the committed snapshot is allowed to lag
    (it is rebuilt in the follow-up, the source change is unreachable, the
    artifact no longer embeds …). A stale snapshot is otherwise the exact shape
    that shipped #644, so the exception must be an argument on the PR, not a
    flag in a shell history.
    """
    return _gate_waiver(body, "snapshot-gate-waiver")

def jsx_text_waiver(body: str) -> tuple[comment_grant | None, list[str]]:
    """Read the PR-body jsx-text-gate exception; ``(grant, problems)``.

    Same contract as :func:`artifact_waiver` — one entry, a real reason, prose
    only — under a token of its own, so waiving one gate is never a side effect
    of waiving another.
    """
    return _gate_waiver(body, "jsx-text-gate-waiver")

def artifact_waiver(body: str) -> tuple[comment_grant | None, list[str]]:
    """Read the PR-body artifact-gate exception; ``(grant, problems)``.

    Same contract as :func:`comment_waiver` — one entry, a real reason, prose
    only — under a token of its own, so waiving one gate is never a side effect
    of waiving the other.
    """
    return _gate_waiver(body, "artifact-gate-waiver")

def lockfile_waiver(body: str) -> tuple[comment_grant | None, list[str]]:
    """Read the PR-body lockfile-gate exception; ``(grant, problems)``.

    Same contract as :func:`comment_waiver` — one entry, a real reason, prose
    only — under a token of its own, so waiving one gate is never a side effect
    of waiving the other. Deliberately present even though a missing pin has no
    legitimate exception: the alternative is a refusal with no escape hatch at
    all, and the honesty of the channel is what makes an exception visible in
    the PR the maintainer reads.
    """
    return _gate_waiver(body, "lockfile-gate-waiver")

def _gate(repo: str, pr: int, expect_head: str | None, *, allow_cjk: bool, do_merge: bool, base: str = DEFAULT_BASE, runner = None, waiver: str | Path | None = None, comment_gate: bool = True, artifact_drift: bool = True, body_gate: bool = True, lockfile_gate: bool = True, snapshot_gate: bool = True, jsx_text_gate: bool = True, test_boundary_gate: bool = True, lock_dual_generation_gate: bool = True, merged_check_gate: bool = True) -> int:
    status, data, stderr = gh_api(f"repos/{repo}/pulls/{pr}", runner = runner)

    if status != 200:
        print(f"❌ GET pull request failed: {_failure_detail(status, data, stderr)}", file = sys.stderr)
        return 1

    # The waiver is validated against the head the payload actually carries —
    # not against ``--expect-head``, which is the caller's claim.  A waiver for
    # a different commit must never authorise this one.
    grant: waiver | None = None

    if waiver is not None:
        payload_head = (data.get("head") or {}).get("sha") or ""
        grant, waiver_problems = read_waiver(waiver, repo = repo, pr = pr, head = payload_head)

        if waiver_problems:
            for problem in waiver_problems:
                print(f"❌ {problem}", file = sys.stderr)

            print("MERGE REFUSED — the waiver does not cover this merge", file = sys.stderr)
            return 1

    problems = check_pr(data, expect_head, allow_cjk = allow_cjk, base = base)

    # Verify-ledger join (2026-12-08 ruling): pilot repos must have a recorded
    # run for THIS head; other repos get the advisory line. Runs after
    # check_pr so the body `head=` shape problems are the first report.
    payload_head = (data.get("head") or {}).get("sha") or ""
    # 2026-12-17 用户裁决 B: when the body declares the closure triple (lanes=)
    # the ledger must cover adv/mut/seam, not merely "some record for this head".
    # 2026-12-17 用户裁决 B: when the body declares the closure triple (a
    # *complete* lanes=) the ledger must cover adv/mut/seam, not merely "some
    # record for this head".  Completeness is decided by the same predicate
    # the record parser uses — a delta (`lanes=mut`) is a legitimate narrower
    # statement and must not demand three reports (S1, adv/seam reviews).
    body_fields = _record_fields(data.get("body") or "")
    _declares_lanes = _lanes_complete(body_fields.get("lanes", ""))
    join_problems, join_advisory = ledger_join(repo, payload_head, require_lanes = _declares_lanes)

    if join_problems:
        problems.extend(join_problems)
    elif join_advisory:
        print(f"ℹ️ verify ledger join: {join_advisory}")

    comment_body_grant, _comment_waiver_problems = comment_waiver(data.get("body") or "")
    artifact_grant, _artifact_waiver_problems = artifact_waiver(data.get("body") or "")
    # The comment gate runs BEFORE the waiver split, and its refusals are held
    # apart from `problems` rather than merged into them. Merging first would
    # have made "--waiver never covers the comment gate" a property of the
    # ORDER of two statements, not of a guard: review round 3 widened
    # `_WAIVABLE_C3_RE` and moved the merge above the split, and the signed
    # waiver suppressed an unanchored claim. Keeping them in a separate list
    # that `split_waivable` never sees makes the property structural.
    gated: list[str] = []

    if comment_gate:
        payload_head = (data.get("head") or {}).get("sha") or ""
        # `head.ref` is the branch name GitHub always sends; it is what makes
        # `git fetch origin refs/heads/<ref>` legal on a narrow-refspec clone.
        payload_branch = (data.get("head") or {}).get("ref") or ""
        gated = comment_gate_problems(repo, pr, payload_head, branch = payload_branch, runner = runner)

        if gated and (comment_body_grant is not None):
            print(f"🔓 {COMMENT_GATE_CATEGORY}-waiver (PR body): {comment_body_grant.entry!r} — " f"reason: {comment_body_grant.reason}")
            print(f"   suppressed {len(gated)} {COMMENT_GATE_CATEGORY} refusal(s); " "the signed --waiver file never covers this gate")
            gated = []
    elif comment_body_grant is not None:
        print(f"🔓 {COMMENT_GATE_CATEGORY}-waiver declared but the gate was skipped (--no-comment-gate)")

    # The body gate is the third member of the family: it reads the SAME body
    # the merge payload carries, its refusals land in `gated` (never in the
    # list `split_waivable` sees), and the PR-body `body-gate-waiver:` entry is
    # its only exception — the signed `--waiver` file cannot reach it either.
    body_grant, _body_waiver_problems = body_waiver(data.get("body") or "")

    if body_gate:
        payload_body = data.get("body") or ""
        body_problems_found = body_gate_problems(payload_body, runner = runner)

        if body_problems_found and (body_grant is not None):
            print(f"🔓 {BODY_GATE_CATEGORY}-waiver (PR body): {body_grant.entry!r} — reason: {body_grant.reason}")
            print(f"   suppressed {len(body_problems_found)} {BODY_GATE_CATEGORY} refusal(s); the signed --waiver file never covers this gate")
        else:
            gated.extend(body_problems_found)
    else:
        if body_grant is not None:
            print(f"🔓 {BODY_GATE_CATEGORY}-waiver declared but the gate was skipped (--no-body-gate)")
        else:
            print(f"⏭️  {BODY_GATE_CATEGORY}: SKIPPED by --no-body-gate on #{pr} — no PR-body prose check ran")

    if grant is not None:
        problems, suppressed = split_waivable(problems)
        detail = "; ".join(suppressed) if suppressed else "nothing (waiver unused)"
        print(f"🔓 waiver: {grant.path} (signed {grant.signed}) — suppressed: {detail}")

    # The artifact gate rides the SAME channel: its refusals are appended to
    # `gated`, the list `split_waivable` never sees, so `--waiver` cannot
    # suppress them either — and a PR that touches neither root is a LOUD skip
    # instead of a green line that certifies nothing.
    if artifact_drift:
        artifact_problems = artifact_drift_problems(repo, pr, runner = runner)

        if artifact_problems and (artifact_grant is not None):
            print(f"🔓 {ARTIFACT_GATE_CATEGORY}-waiver (PR body): {artifact_grant.entry!r} — reason: {artifact_grant.reason}")
            print(f"   suppressed {len(artifact_problems)} {ARTIFACT_GATE_CATEGORY} refusal(s)")
        else:
            gated.extend(artifact_problems)
    else:
        if artifact_grant is not None:
            print(f"🔓 {ARTIFACT_GATE_CATEGORY}-waiver declared but the gate was skipped (--no-artifact-gate)")
        else:
            # A break-glass skip must leave a trace in the merge log, exactly
            # like the comment gate's: an unrecorded skip is a green line that
            # certifies nothing (round 2 of this PR).
            print(f"⏭️  {ARTIFACT_GATE_CATEGORY}: SKIPPED by --no-artifact-gate on #{pr} — no contract/binding comparison ran")

    # The lockfile gate is the fourth member of the family, and it rides the
    # same channel for the same structural reason: `gated` is the list
    # `split_waivable` never sees, so the signed `--waiver` file cannot reach
    # it either. Its own category prefix keeps it out of the waivable set in
    # `split_waivable` (the callee-side guard — see that function), and its
    # exception channel is the PR-body `lockfile-gate-waiver:` entry, exactly
    # like the comment / body / artifact gates.
    lockfile_grant, _lockfile_waiver_problems = lockfile_waiver(data.get("body") or "")

    if lockfile_gate:
        payload_head = (data.get("head") or {}).get("sha") or ""
        payload_branch = (data.get("head") or {}).get("ref") or ""
        lockfile_problems_found = lockfile_pin_problems(repo, pr, runner = runner, head = payload_head, branch = payload_branch)

        if lockfile_problems_found and (lockfile_grant is not None):
            print(f"🔓 {LOCKFILE_GATE_CATEGORY}-waiver (PR body): {lockfile_grant.entry!r} — reason: {lockfile_grant.reason}")
            print(f"   suppressed {len(lockfile_problems_found)} {LOCKFILE_GATE_CATEGORY} refusal(s); the signed --waiver file never covers this gate")
        else:
            gated.extend(lockfile_problems_found)
    else:
        if lockfile_grant is not None:
            print(f"🔓 {LOCKFILE_GATE_CATEGORY}-waiver declared but the gate was skipped (--no-lockfile-gate)")
        else:
            print(f"⏭️  {LOCKFILE_GATE_CATEGORY}: SKIPPED by --no-lockfile-gate on #{pr} — no same-day-pin comparison ran")

    # The snapshot gate is the FIFTH member of the family, and it rides the same
    # channel for the same structural reason: `gated` is the list
    # `split_waivable` never sees, so the signed `--waiver` file cannot reach a
    # stale committed bundle. Its category has its own clause in
    # `split_waivable` too (the callee-side guard), and its one exception is the
    # PR-body `snapshot-gate-waiver:` entry.
    #
    # The manifest is read at `base.sha`, not at the head: a PR that deleted or
    # narrowed `derived-artifacts.toml` would otherwise certify itself.
    snapshot_grant, _snapshot_waiver_problems = snapshot_waiver(data.get("body") or "")

    if snapshot_gate:
        payload_base = (data.get("base") or {}).get("sha") or ""
        stale, structural = snapshot_gate_verdict(repo, pr, payload_base, runner = runner)

        if stale and (snapshot_grant is not None):
            print(f"🔓 {SNAPSHOT_GATE_CATEGORY}-waiver (PR body): {snapshot_grant.entry!r} — reason: {snapshot_grant.reason}")
            print(f"   suppressed {len(stale)} {SNAPSHOT_GATE_CATEGORY} refusal(s); the signed --waiver file never covers this gate, and neither does the body entry reach a manifest the gate could not read")
        else:
            gated.extend(stale)

        gated.extend(structural)
    else:
        if snapshot_grant is not None:
            print(f"🔓 {SNAPSHOT_GATE_CATEGORY}-waiver declared but the gate was skipped (--no-snapshot-gate)")
        else:
            print(f"⏭️  {SNAPSHOT_GATE_CATEGORY}: SKIPPED by --no-snapshot-gate on #{pr} — no stale-snapshot comparison ran")

    # The JSX/Vue comment-text gate is the SIXTH member of the family, and it
    # rides the same channel for the same structural reason: `gated` is the
    # list `split_waivable` never sees, so the signed `--waiver` file cannot
    # reach a rendered-comment regression either. Its category has its own
    # clause in `split_waivable` (the callee-side guard), and its one exception
    # is the PR-body `jsx-text-gate-waiver:` entry.
    jsx_grant, _jsx_waiver_problems = jsx_text_waiver(data.get("body") or "")

    if jsx_text_gate:
        payload_head = (data.get("head") or {}).get("sha") or ""
        payload_branch = (data.get("head") or {}).get("ref") or ""
        jsx_problems_found = jsx_text_gate_problems(repo, pr, payload_head, branch = payload_branch, runner = runner)

        if jsx_problems_found and (jsx_grant is not None):
            print(f"🔓 {JSX_TEXT_GATE_CATEGORY}-waiver (PR body): {jsx_grant.entry!r} — reason: {jsx_grant.reason}")
            print(f"   suppressed {len(jsx_problems_found)} {JSX_TEXT_GATE_CATEGORY} refusal(s); the signed --waiver file never covers this gate")
        else:
            gated.extend(jsx_problems_found)
    else:
        if jsx_grant is not None:
            print(f"🔓 {JSX_TEXT_GATE_CATEGORY}-waiver declared but the gate was skipped (--no-jsx-text-gate)")
        else:
            print(f"⏭️  {JSX_TEXT_GATE_CATEGORY}: SKIPPED by --no-jsx-text-gate on #{pr} — no JSX/Vue rendered-text scan ran")

    if test_boundary_gate:
        payload_head = (data.get("head") or {}).get("sha") or ""
        payload_branch = (data.get("head") or {}).get("ref") or ""
        gated.extend(test_boundary_problems(repo, pr, payload_head, branch = payload_branch, runner = runner))
    else:
        print(f"⏭️  {TEST_BOUNDARY_CATEGORY}: SKIPPED by --no-test-boundary on #{pr} — no removed-test-block count ran")

    # The eighth member: the same dependency in two generations, compared
    # between the PR's base and its head. It rides the same channel for the same
    # structural reason as its seven siblings — `gated` is the list
    # `split_waivable` never sees, so the signed `--waiver` file cannot reach a
    # dual generation this merge would introduce — and it has no PR-body entry
    # at all: the one release is the break-glass flag below, which is louder in a
    # merge log than a sentence nobody re-reads.
    if lock_dual_generation_gate:
        payload_base = (data.get("base") or {}).get("sha") or ""
        payload_head = (data.get("head") or {}).get("sha") or ""
        gated.extend(lock_dual_generation_problems(repo, pr, payload_base, payload_head, runner = runner))
    else:
        print(f"⏭️  {LOCK_DUAL_GENERATION_CATEGORY}: SKIPPED by --no-lock-dual-generation on #{pr} — no base-vs-head lock comparison ran")

    # The ninth member: a pull request whose base lags the target base branch
    # must carry a `merged-check:` declaration that the head merged onto that
    # branch was compiled (L14688). It rides the same channel as its eight siblings — `gated`
    # is the list `split_waivable` never sees, so the signed --waiver file cannot
    # reach it — and its declaration is NOT a waiver: it is the evidence the gate
    # requires before the product of the merge can be known to compile. The gate
    # reads the declaration only; it never runs cargo or vue-tsc.
    if merged_check_gate:
        payload_base = (data.get("base") or {}).get("sha") or ""
        payload_head = (data.get("head") or {}).get("sha") or ""
        payload_body = data.get("body") or ""
        gated.extend(merged_check_problems(repo, pr, payload_base, payload_head, payload_body, base = base, runner = runner))
    else:
        print(f"⏭️  {MERGED_CHECK_CATEGORY}: SKIPPED by --no-merged-check on #{pr} — no base-vs-{base} compile declaration check ran")

    problems = [*problems, *gated]

    if problems:
        for p in problems:
            print(f"❌ {p}", file = sys.stderr)

        print("MERGE REFUSED — fix every item above, then re-run", file = sys.stderr)
        return 1

    title = data.get("title") or ""
    head = (data.get("head") or {}).get("sha") or ""
    print(f"✅ gate passed: head={head[:12]} title={title!r}")

    if not do_merge:
        print("(check mode only; re-run with `merge` to squash from this state)")
        return 0

    # GitHub's default squash body is a list of the PR's commit titles, and
    # that list drops every trailer line -- Co-authored-by, Signed-off-by --
    # on the floor.  Thirty kotama merges lost their attribution that way
    # (#161..#191) before anyone read the resulting commit.  So the trailers
    # are read off the PR's commits and passed explicitly as the squash body.
    trailers = _pull_trailers(repo, pr, runner)

    # Pin the squash subject to the title the gate ACTUALLY VALIDATED. Without
    # commit_title GitHub DERIVES the subject; under this organisation's
    # squash_merge_commit_title=COMMIT_OR_PR_TITLE setting a single-commit PR
    # (the normal shape after review amends) then lands its head commit's own
    # subject, so a commit message that diverged from the PR title shipped
    # verbatim. That is the pr-title-pollution family: ten markers in
    # _alerts/log between probe-x (2026-11-20) and hikari #1900 (2026-12-12),
    # across every observed cause — post-amend divergence (plana #634, hikari
    # #1875/#1900), title-edit propagation races (ayane #36, kirino #228/#232,
    # hikari #1654), and divergence at PR creation (hikari #1852: the lane
    # committed one wording and titled the PR another). Pinning the validated
    # title covers all three, including causes nobody diagnosed.
    #
    # The pinned string is _pin_title(title), NOT the raw title and NOT the
    # check form: the checks lint the normalised form (zero-width stripped AND
    # digits transliterated), but the pin must only strip what can never land
    # in a subject (zero-width, edge whitespace) — it keeps the author's
    # content otherwise, numerals included. The readback below compares
    # against the SAME string, so a raw title that slipped through cannot
    # self-certify.
    #
    # measured: dropping commit_title reds six payload assertions, pinning
    # the raw title reds the zero-width test, and dropping the pin only on
    # the trailer branch reds the trailer-path test.
    pinned_title = f"{_pin_title(title)} (#{pr})"
    payload = {"merge_method": "squash", "sha": head, "commit_title": pinned_title}

    if trailers:
        # Body only: the title travels in commit_title above. A title inside
        # commit_message came out twice on #332, and with an explicit
        # commit_title the server no longer supplies one — so the body must
        # keep carrying trailers ONLY.
        payload["commit_message"] = "\n".join(trailers)

    status, merged, stderr = gh_api(
        f"repos/{repo}/pulls/{pr}/merge",
        method = "PUT",
        # `sha` pins the head the gate just validated: GitHub answers 409 when
        # the head has moved, so a push landing between the GET above and this
        # PUT can no longer be merged unvalidated.  (Without it the same-process
        # design merely removes the human step, not the race.)
        payload = payload,
        runner = runner
    )

    if status not in (200, 201):
        print(f"❌ merge request failed: {_failure_detail(status, merged, stderr)}", file = sys.stderr)
        return 1

    merged_sha = str(merged.get("sha") or "")

    if (merged.get("merged") is not True) or not merged_sha:
        # The merge may or may not have landed; do not claim either way, and do
        # not build a readback endpoint out of an empty SHA (it would hit the
        # list/latest-commit endpoint instead of the squash commit).
        print(
            "🚨 MERGE-RESPONSE-ANOMALY: the API answered without a merged=true + sha "
            f"pair ({json.dumps(merged)[:160]}) — check the PR state by hand before retrying "
            "(a retry of an already-merged PR is harmless, but do not assume success here)"
        )
        return 2

    print(f"✅ squash merged → {merged_sha[:12]}")

    expected_subject = pinned_title
    subject: str | None = None
    attempts = 0

    for attempt in (1, 2):  # cannot read ≠ polluted — one transport retry
        attempts = attempt
        status, commit, _stderr = gh_api(f"repos/{repo}/commits/{merged_sha}", runner = runner)

        if status == 200:
            # An empty/absent message is "cannot read", not "polluted" — and an
            # unguarded splitlines()[0] would raise IndexError AFTER the merge
            # already landed, exiting rc 1 ("nothing merged") and inviting a
            # retry of an irreversible action.
            message = ((commit.get("commit") or {}).get("message") or "").strip()

            if message:
                subject = message.splitlines()[0]

            break

        if attempt == 1:
            time.sleep(3)

    if subject is None:
        print(f"🚨 COMMIT-GET-FAILED: the merge happened but the commit subject is unreadable " f"({attempts} attempt(s)) — verify the log by hand; no pollution marker written " "(cannot read ≠ polluted)")
        return 2

    if subject != expected_subject:
        print(f"🚨 squash subject {subject!r} ≠ expected {expected_subject!r} — the caller " "(workspace wrapper) owns the sticky pollution alert for this outcome")
        return 2

    print(f"✅ merged subject verified: {subject}")
    return 0

_TRAILER_PREFIXES = ("Co-authored-by:", "Signed-off-by:", "Acked-by:", "Reviewed-by:", "Tested-by:")

def _pull_trailers(repo: str, pr: int, runner) -> list[str]:
    """Trailer lines from every commit on the PR, deduplicated, in order.

    Every line of every commit message is scanned, not just a trailing block:
    the family's shape is `Co-authored-by` / `AI-generated with …` /
    `Signed-off-by`, and the AI note in the middle breaks git's contiguous
    trailer rule, so a block-only read dropped real attribution (the #333
    incident). A line that begins with a trailer prefix is attribution wherever
    it sits; prose that merely quotes one does not begin with it. A commit list
    that cannot be read yields no trailers -- the merge goes ahead as it did
    before, with GitHub's default body, rather than being blocked on a read.
    """
    status, response, _stderr = gh_api(f"repos/{repo}/pulls/{pr}/commits?per_page=100", runner = runner)
    # `gh_api` wraps a non-object JSON body as {"_raw": <value>}; a commit list
    # is an array, so that is where it is.
    commits = response.get("_raw") if isinstance(response, dict) else None

    if (status != 200) or not isinstance(commits, list):
        return []

    seen: set[str] = set()
    trailers: list[str] = []

    for entry in commits:
        message = ((entry.get("commit") or {}).get("message") or "").strip()

        if not message:
            continue

        # Every line of the message, not git's contiguous tail block. This is
        # attribution collection, not trailer parsing: the family's commit shape
        # is `Co-authored-by` / `AI-generated with …` / `Signed-off-by`, and the
        # AI note in the middle breaks git's block rule — #333's own squash kept
        # the sign-off and lost the co-author a second time. A line that begins
        # with a trailer prefix is attribution wherever it sits; prose that quotes
        # one does not begin with it.
        for line in message.splitlines():
            stripped = line.strip()

            if stripped.startswith(_TRAILER_PREFIXES) and (stripped not in seen):
                seen.add(stripped)
                trailers.append(stripped)

    return trailers

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog = "celestia-devtools pr-merge-gate", description = "Pre-squash-merge gate: title / head / verify-record checks + guarded squash.")
    sub = parser.add_subparsers(dest = "cmd", required = True)

    for name in ("check", "merge"):
        sp = sub.add_parser(name)
        sp.add_argument("--repo", required = True, help = "OWNER/NAME")
        sp.add_argument("--pr", required = True, type = int)
        sp.add_argument("--expect-head", required = True, default = None, help = "head SHA verified by the review rounds (prefix ok)")
        sp.add_argument("--allow-cjk", action = "store_true", help = "repo allows CJK summaries (easy-hydro family)")
        sp.add_argument("--base", default = DEFAULT_BASE, help = "branch the gate may merge into")
        sp.add_argument("--waiver", default = None, metavar = "PATH", help = "signed recorded-exception file " "(_alerts/pr-merge-waiver-<repo>-<pr>.md); suppresses ONLY the " "`verify record c3=<n> < 3` refusal, every other check still runs " "— it does NOT cover the comment gate or the body gate")
        sp.add_argument("--no-comment-gate", dest = "comment_gate", action = "store_false", help = "skip the behaviour-claim comment gate (break-glass: the ONLY " "supported exception is the PR-body " "`comment-gate-waiver: <reason>` entry, which needs no flag)")
        sp.add_argument("--no-artifact-gate", dest = "artifact_drift", action = "store_false", help = "skip the WIT-vs-bindings drift gate (the ONLY supported exception is the PR-body `artifact-gate-waiver: <reason>` entry, which needs no flag)")
        sp.add_argument("--no-body-gate", dest = "body_gate", action = "store_false", help = "skip the PR-body prose gate (break-glass: the ONLY supported exception is the PR-body `body-gate-waiver: <reason>` entry, which needs no flag)")
        sp.add_argument("--no-lockfile-gate", dest = "lockfile_gate", action = "store_false", help = "skip the same-day-pin lockfile gate (break-glass: the ONLY supported exception is the PR-body `lockfile-gate-waiver: <reason>` entry, which needs no flag)")
        sp.add_argument("--no-snapshot-gate", dest = "snapshot_gate", action = "store_false", help = "skip the stale-committed-snapshot gate (break-glass: the ONLY supported exception is the PR-body `snapshot-gate-waiver: <reason>` entry, which needs no flag)")
        sp.add_argument("--no-jsx-text-gate", dest = "jsx_text_gate", action = "store_false", help = "skip the JSX/Vue rendered-comment-text gate (break-glass: the ONLY supported exception is the PR-body `jsx-text-gate-waiver: <reason>` entry, which needs no flag)")
        sp.add_argument("--no-test-boundary", dest = "test_boundary_gate", action = "store_false", help = "skip the removed-test-block gate (break-glass: the ONLY supported exception is a `+` comment line `tests-retired: <exact path> — <reason>` in the diff, which needs no flag)")
        sp.add_argument("--no-lock-dual-generation", dest = "lock_dual_generation_gate", action = "store_false", help = "skip the newly-introduced lock dual-generation gate (break-glass: there is no waiver entry and no body channel — a pre-existing dual generation is already reported without a flag, so this flag is for a merge that must land while the increment is understood and tracked)")
        sp.add_argument("--no-merged-check", dest = "merged_check_gate", action = "store_false", help = "skip the merged-check declaration gate (break-glass: only when the base-vs-target-branch compare endpoint is unavailable — the normal channel is the PR-body `merged-check: <reason>` declaration, which needs no flag)")

    args = parser.parse_args(argv)
    return _gate(args.repo, args.pr, args.expect_head, allow_cjk = args.allow_cjk, do_merge = args.cmd == "merge", base = args.base, waiver = args.waiver, comment_gate = args.comment_gate, artifact_drift = args.artifact_drift, body_gate = args.body_gate, lockfile_gate = args.lockfile_gate, snapshot_gate = args.snapshot_gate, jsx_text_gate = args.jsx_text_gate, test_boundary_gate = args.test_boundary_gate, lock_dual_generation_gate = args.lock_dual_generation_gate, merged_check_gate = args.merged_check_gate)

if __name__ == "__main__":
    raise SystemExit(main())
