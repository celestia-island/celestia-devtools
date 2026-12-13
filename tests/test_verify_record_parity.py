#!/usr/bin/env python3
"""Cross-implementation parity for the ``verify:`` record.

Two parsers read the same line independently: the authority — the workspace
scanner ``_tools/verify_account.py`` (runs pre-merge as skill step 6 and every
6 h over merged PRs; pure entry point ``check_payloads(items) -> list[Finding]``)
— and the mirror — ``celestia_devtools.vcs.pr_gate.body_problems(body)``, the
merge chain's own copy of the regex, the tokeniser and the predicates, kept in
step by hand.

The mirror declares itself subordinate ("must never be LOOSER than that  # comment-gate-ok: the mirror's own contract (pr_gate.py header); the mutation evidence is the three planted-drift tests below, each also run as a real-file mutation (PR body table)
detector") but nothing pinned the two together: devtools #339 added ``actual=``
to the mirror because the authority had accepted it for five days and nobody
noticed — the sync was an event, not an invariant. This module is the
invariant. Every body in the corpus goes through BOTH parsers and the verdicts
must agree: ``check_payloads(...) == []`` exactly when ``body_problems(...) == []``.
The vocabulary is pinned separately so a field added to one side and not the
other is NAMED rather than merely counted as one disagreeing body.

Parity is of the VERDICT (accept or refuse), never of the reason: the mirror  # comment-gate-ok: definitional — `disagreements()` compares two booleans; a body both sides refuse on different legs counts as agreement (`rounds=7 … hardcap=maybe`: the authority returns the hardcap enum first, the mirror lists the cap and the enum)
reports every failing leg at once while the authority returns on its first
problem, so a body both refuse for different legs agrees by design (the
``clean > rounds alone`` family below is where that shows).

The claim is scoped to the corpus on purpose. The two parsers DO disagree by
design on a small, ENUMERATED set of bodies, and every member is declared below
and asserted in its one allowed direction (the mirror may be stricter, never  # comment-gate-ok: definitional — the corpus compares verdicts, never reasons
looser) rather than papered over by a corpus that never meets it. There are two  # comment-gate-ok: continuation of the definitional sentence above
members today:

* ``STRICTER_ON_MIRROR`` — a real prose record with a fenced ``verify:`` sample
  beside it (MUT:mirror-loosened-fenced — deleting the mirror's fenced branch
  reds exactly the two closed-fence bodies of that assertion; run as a real-file
  mutation, PR body M10): the authority ignores the fence, the merge chain
  refuses the body ("a verify record hides inside a fenced block"; pinned on the
  mirror's own side in test_pr_gate.py).
* ``HEAD_LESS_C3`` — a c3 record with no ``head=`` join key (#372): the merge chain
  refuses it, the authority accepts it. The authority scans bodies and never
  sees a PR head, so presence is the most it COULD check — and today it checks
  the key's shape only when the key is present, never its presence. Making it
  require the key is a workspace policy change this module does not make (the
  divergence is declared and pinned here instead).

A third divergence is added the same way: one more entry in the list it belongs
to, one more parametrized case, and a line in this docstring — NOT a new
bespoke singleton.

Scope. Waiver tokens (``comment-gate-waiver:`` and friends) are validated by the
mirror only — the comment / artifact / body gates have no workspace counterpart —
so the corpus carries none. Everything else the authority judges about a record
is in the corpus: each required field missing, an unknown field, non-integer
counters, both enums, every arithmetic predicate with its accepting AND refusing
boundary, the structural-exemption lane in all four of its failing shapes, the
``c3`` floor, ``rounds >= max(4, c3+1)``, duplicate fields, two records, fenced /
quoted / unreadable / absent records, and the presentation forms both strippers
must see through (``**c3=3**``, ``doc_lint=`` underscore keys, a list-item record,
the ``合计:`` alias).

The parity assertion is the mutation target: plant a divergence in EITHER
parser (loosen one predicate, drop one known field) and at least one corpus
body flips its verdict on one side only. ``test_planted_drift_is_caught``
demonstrates the mechanism on the mirror itself, in both directions the
mirror's contract names — too strict (a known field refused, the exact #339
drift) and too loose (a refusing predicate removed).
"""
from __future__ import annotations
import importlib.util
import inspect
import sys
import pytest
from celestia_devtools.vcs import pr_gate as pr_gate_module

#: The authority lives in the workspace, not in this repository. Resolve it
#: through the mirror's own workspace-root constant so ``CELESTIA_WORKSPACE_ROOT``
#: moves both together; absent (a checkout outside the workspace, a CI runner)
#: parity is NOT verifiable and the module says so instead of passing.
AUTHORITY_PATH = pr_gate_module._WORKSPACE_ROOT / "_tools" / "verify_account.py"

if not AUTHORITY_PATH.exists():
    pytest.skip(f"authority {AUTHORITY_PATH} is not present; parity is only verifiable inside the workspace", allow_module_level = True)

spec = importlib.util.spec_from_file_location("celestia_verify_account_authority", AUTHORITY_PATH)
authority = importlib.util.module_from_spec(spec)
# dataclasses resolve string annotations through sys.modules[cls.__module__].
sys.modules[spec.name] = authority
spec.loader.exec_module(authority)

def authority_verdict(body: str) -> bool:
    # True when the authority finds the body compliant (no Finding).
    items = [{"number": 1, "url": "https://example.invalid/pr/1", "mergedAt": "2026-11-30T00:00:00Z", "body": body}]
    return authority.check_payloads(items) == []

def mirror_verdict(body: str) -> bool:
    # True when the mirror finds the body clean (no problem). Called through the
    # module attribute so a test can monkeypatch the mirror the way a drifting
    # edit would change it.
    return pr_gate_module.body_problems(body) == []

def disagreements() -> list[str]:
    return [name for name, body, _ in CORPUS if authority_verdict(body) != mirror_verdict(body)]

# ── corpus ──────────────────────────────────────────────────────────────────
# (name, body, expected): True = both accept, False = both refuse. One append
# per line is the house layout (one statement per physical line); the comment
# above each run names the predicate or shape it pins.
BASE = "Add the thing and update the docs.\n\n"
R = "rounds={r} clean={c} S0=0 S1=0 S2=0 S3=0 gates=1 hardcap={hc} budget={b} post-cap=0"
NO_C3 = "verify: rounds=1 clean={c} gates={g} s0={s0} s1={s1} s2=0 s3=0 hardcap=no"

#: The c3-lane ledger join key (2026-12-08 verify-chain closure, #372). The
#: merge chain refuses a c3 record that does not name the head its closing  # comment-gate-ok: pinned by tests/test_pr_gate.py::test_verify_chain_join
#: rounds ran on, so every c3 body in the corpus carries one. Its VALUE is never  # comment-gate-ok: continuation of the sentence above
#: cross-checked here — check_pr joins it against the PR's real head, and this
#: module only compares the body-level verdicts.
HEAD = "a1b2c3d4e5f6"

def rec(**kw) -> str:
    # A well-formed record with overrides; extra keys ride as ` key=value`.
    # head=None omits the join key — that body is the declared asymmetry below.
    kw.setdefault("r", 4)
    kw.setdefault("c", 3)
    kw.setdefault("hc", "no")
    kw.setdefault("b", "ok")
    head = kw.pop("head", HEAD)
    tail = "".join(f" {k}={v}" for k, v in kw.items() if k not in {"r", "c", "hc", "b"})
    return f"verify: {R.format(**kw)}{tail}" + (f" head={head}" if head else "")

CORPUS: list[tuple[str, str, bool]] = []
# accepting shapes
CORPUS.append(("plain c3=3", BASE + rec(c3 = 3), True))
CORPUS.append(("c3=4 stronger", BASE + rec(r = 5, c = 4, c3 = 4), True))
CORPUS.append(("structural exemption (doc lane)", BASE + NO_C3.format(c = 1, g = 1, s0 = 0, s1 = 0), True))
CORPUS.append(("hardcap with overtime", BASE + rec(r = 6, c = 3, hc = "yes", b = "exhausted@3", c3 = 3), True))
CORPUS.append(("post-cap under hardcap", BASE + "verify: rounds=6 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=yes budget=ok post-cap=1 c3=3 head=a1b2c3d4e5f6", True))
CORPUS.append(("actual over cap under hardcap", BASE + rec(r = 6, c = 3, hc = "yes", c3 = 3, actual = 13), True))
CORPUS.append(("actual == rounds", BASE + rec(c3 = 3, actual = 4), True))
CORPUS.append(("actual == clean+1", BASE + rec(c = 3, actual = 4), True))
CORPUS.append(("actual == c3+1", BASE + rec(c3 = 3, actual = 4), True))
CORPUS.append(("actual == cap without hardcap", BASE + rec(r = 4, c = 3, c3 = 3, actual = 6), True))
CORPUS.append(("actual == cap+1 under hardcap", BASE + rec(r = 6, c = 3, hc = "yes", c3 = 3, actual = 7), True))
CORPUS.append(("gates split + hardware", BASE + rec(c3 = 3) + " gates-behavior=3 gates-static=2 hardware=node-ci-2", True))
CORPUS.append(("decorated record", BASE + "**verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3 head=a1b2c3d4e5f6**", True))
CORPUS.append(("whole-line backticks", BASE + "`verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3 head=a1b2c3d4e5f6`", True))
CORPUS.append(("uppercase keys and values", BASE + "verify: Rounds=4 Clean=3 S0=0 S1=0 S2=0 S3=0 Gates=1 HardCap=NO Budget=OK PostCap=0 C3=3 HEAD=1234567", True))
CORPUS.append(("list-item record", BASE + "- verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3 head=a1b2c3d4e5f6", True))
# Parallel accounting (2026-12-04 field law): the authority accepts
# `parallel=3` + `parallel-kinds=123` and relaxes the serial rounds floor to
# rounds >= c3; the mirror must agree on every direction.
CORPUS.append(("parallel batch accepted", BASE + rec(r = 3, c3 = 3) + " parallel=3 parallel-kinds=123", True))
CORPUS.append(("parallel with overtime rounds", BASE + rec(r = 6, c = 4, c3 = 4) + " parallel=3 parallel-kinds=123", True))
CORPUS.append(("parallel on a dirty streak refuses", BASE + rec(r = 3, c = 0, c3 = 3) + " parallel=3 parallel-kinds=123", False))
CORPUS.append(("parallel kinds permuted multiset accepts", BASE + rec(r = 3, c3 = 3) + " parallel=3 parallel-kinds=321", True))
CORPUS.append(("parallel kinds duplicated multiset accepts", BASE + rec(r = 3, c3 = 3) + " parallel=3 parallel-kinds=1123", True))
CORPUS.append(("parallel kinds malformed refuses", BASE + rec(r = 3, c3 = 3) + " parallel=3 parallel-kinds=12", False))
CORPUS.append(("parallel batch size refuses", BASE + rec(r = 4, c3 = 3) + " parallel=4 parallel-kinds=123", False))
CORPUS.append(("parallel without kinds refuses", BASE + rec(r = 3, c3 = 3) + " parallel=3", False))
CORPUS.append(("serial floor unchanged without parallel", BASE + rec(r = 3, c3 = 3), False))
CORPUS.append(("CJK alias and full-width colon", BASE + "合计：rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3 head=a1b2c3d4e5f6", True))
CORPUS.append(("trailing CJK parenthesis", BASE + "verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3 head=a1b2c3d4e5f6（见 #1234）", True))
CORPUS.append(("record only, no prose", rec(c3 = 3), True))
# required fields, one at a time
CORPUS.append(("missing rounds", BASE + rec(c3 = 3).replace("rounds=4 ", "", 1), False))
CORPUS.append(("missing clean", BASE + rec(c3 = 3).replace("clean=3 ", "", 1), False))
CORPUS.append(("missing s0", BASE + rec(c3 = 3).replace("S0=0 ", "", 1), False))
CORPUS.append(("missing s1", BASE + rec(c3 = 3).replace("S1=0 ", "", 1), False))
CORPUS.append(("missing s2", BASE + rec(c3 = 3).replace("S2=0 ", "", 1), False))
CORPUS.append(("missing s3", BASE + rec(c3 = 3).replace("S3=0 ", "", 1), False))
CORPUS.append(("missing hardcap (legal since 2026-12-04: legacy bookkeeping)", BASE + rec(c3 = 3).replace("hardcap=no ", "", 1), True))
# vocabulary and value shapes
CORPUS.append(("unknown field", BASE + rec(c3 = 3) + " rounds_actual=13", False))
CORPUS.append(("non-integer counter", BASE + rec(c3 = 3).replace("c3=3", "c3=3x"), False))
CORPUS.append(("float counter", BASE + rec(c3 = 3, actual = "1.5"), False))
CORPUS.append(("hardcap enum", BASE + rec(c3 = 3, hc = "maybe"), False))
CORPUS.append(("budget enum", BASE + rec(c3 = 3, b = "exhausted"), False))
CORPUS.append(("hardware shape", BASE + rec(c3 = 3) + " hardware=Node_CI", False))
# arithmetic predicates, refusing side
CORPUS.append(("rounds=0", BASE + rec(r = 0, c = 0, c3 = 0), False))
CORPUS.append(("rounds over the retired cap (legal since 2026-12-04: no rounds ceiling)", BASE + rec(r = 7, c = 3, c3 = 3), True))
CORPUS.append(("clean > rounds", BASE + rec(r = 3, c = 4, c3 = 3), False))
# ONLY the clean leg fires: 5 > rounds 4, while 4 >= max(4, c3+1) and no other leg moves.
CORPUS.append(("clean > rounds alone", BASE + rec(r = 4, c = 5, c3 = 3), False))
CORPUS.append(("hardcap=yes but rounds<6", BASE + rec(r = 5, c = 3, hc = "yes", c3 = 3), False))
CORPUS.append(("post-cap>0 without hardcap", BASE + rec(c3 = 3).replace("post-cap=0", "post-cap=1"), False))
CORPUS.append(("actual < rounds (with other legs)", BASE + rec(c3 = 3, actual = 3), False))
# ONLY the rounds leg fires: 4 < rounds 6, but 4 >= clean+1 = 3, 4 >= c3+1 = 4, 4 <= cap.
CORPUS.append(("actual < rounds alone", BASE + rec(r = 6, c = 2, hc = "yes", c3 = 3, actual = 4), False))
CORPUS.append(("actual < clean+1 alone", BASE + "verify: rounds=2 clean=2 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 actual=2", False))
CORPUS.append(("actual < c3+1 alone", BASE + rec(r = 4, c = 3, c3 = 5, actual = 4), False))
CORPUS.append(("actual over the retired cap without hardcap (legal since 2026-12-04)", BASE + rec(c3 = 3, actual = 7), True))
# c3 floor and rounds >= max(4, c3+1)
CORPUS.append(("c3=2", BASE + rec(c3 = 2), False))
CORPUS.append(("c3=3 but rounds=3", BASE + rec(r = 3, c = 3, c3 = 3), False))
CORPUS.append(("c3=5 but rounds=5", BASE + rec(r = 5, c = 5, c3 = 5), False))
CORPUS.append(("c3=5 with rounds=6", BASE + rec(r = 6, c = 5, c3 = 5), True))
# structural exemption, each failing leg
CORPUS.append(("no c3, clean=0", BASE + NO_C3.format(c = 0, g = 1, s0 = 0, s1 = 0), False))
CORPUS.append(("no c3, gates=0", BASE + NO_C3.format(c = 1, g = 0, s0 = 0, s1 = 0), False))
CORPUS.append(("no c3, s0=1", BASE + NO_C3.format(c = 1, g = 1, s0 = 1, s1 = 0), False))
CORPUS.append(("no c3, s1=1", BASE + NO_C3.format(c = 1, g = 1, s0 = 0, s1 = 1), False))
# record shape
CORPUS.append(("duplicate field", BASE + rec(c3 = 3) + " c3=3", False))
CORPUS.append(("two records", BASE + rec(c3 = 3) + "\n" + rec(c3 = 3), False))
CORPUS.append(("fenced only", BASE + "```\n" + rec(c3 = 3) + "\n```", False))
CORPUS.append(("indented code block", BASE + "    " + rec(c3 = 3), False))
CORPUS.append(("block quote", BASE + "> " + rec(c3 = 3), False))
CORPUS.append(("unreadable record", BASE + "verify: see the receipt above", False))
CORPUS.append(("no record", BASE, False))
CORPUS.append(("empty body", "", False))

#: The bodies that flip when the mirror stops knowing ``actual``: exactly those
#: the authority ACCEPTS while carrying the field (the refusing ones still
#: refuse on both sides — a different reason is not a different verdict).
ACTUAL_FLIPS = {
    "actual over cap under hardcap", "actual == rounds", "actual == clean+1",
    "actual == c3+1", "actual == cap+1 under hardcap",
    "actual == cap without hardcap",
    # The retired-cap body is itself a 2026-12-04 law body: without
    # `actual` in KNOWN the mirror would refuse it as an unknown field.
    "actual over the retired cap without hardcap (legal since 2026-12-04)",
}

#: The one systematic asymmetry, declared: a prose record WITH a fenced ``verify:``
#: sample. The authority ignores the fence (a code sample beside a real record);
#: the merge chain refuses the body — a record hiding in a fence is a template
#: smell it will not judge around. The mirror may be stricter, never looser, so
#: (MUT:mirror-loosened-fenced, real-file M10: the fenced branch deleted reds
#: exactly the two closed-fence bodies below).
#: these bodies are asserted in that direction only and kept OUT of the parity
#: corpus (where they would read as a drift).
FENCED_SAMPLE = "```\nverify: rounds=1 clean=1\n```\n"
STRICTER_ON_MIRROR = [("prose record + fenced sample after it", BASE + rec(c3 = 3) + "\n\n" + FENCED_SAMPLE), ("prose record + fenced sample before it", BASE + FENCED_SAMPLE + "\n" + rec(c3 = 3)), ("prose record + unclosed fence swallowing a line", BASE + rec(c3 = 3) + "\n\n```\nverify: rounds=1 clean=1")]

#: Declared asymmetry #2 (2026-12-08 verify-chain closure, #372): the merge
#: chain REQUIRES the `head=` ledger join key in the c3 lane, while the workspace
#: authority accepts a body without it — it scans bodies, never a PR head, so it  # comment-gate-ok: verify_account.py:234 is the cited rule
#: can only validate the key's SHAPE. Mirror-stricter is the one direction the
#: mirror's contract allows, and this is where it is pinned: the body is kept
#: OUT of the parity corpus (where it would read as drift) and asserted in that
#: direction only.
#:
#: If the authority ever starts refusing a head-less c3 record as well, the
#: asymmetry has closed and these two assertions say so instead of letting the
#: corpus quietly absorb the change: at that point the body belongs in CORPUS
#: with expected=False and this block is deleted.
HEAD_LESS_C3 = [("c3 lane without the head= join key", BASE + rec(c3 = 3, head = None))]

class test_vocabulary:
    # The three field tables and the shared constants must be the same objects.
    def test_required(self):
        assert authority.REQUIRED == pr_gate_module._REQUIRED_FIELDS

    def test_counters(self):
        assert authority.COUNTERS == pr_gate_module._COUNTER_FIELDS

    def test_known(self):
        assert authority.KNOWN == pr_gate_module._KNOWN_FIELDS

    def test_actual_is_in_every_table_on_both_sides(self):
        # The #339 sync, pinned by name: `actual` is a counter (integer-checked)
        # and known (not refused as unknown) on BOTH sides, required on neither.
        for counters, known, required in ((authority.COUNTERS, authority.KNOWN, authority.REQUIRED), (pr_gate_module._COUNTER_FIELDS, pr_gate_module._KNOWN_FIELDS, pr_gate_module._REQUIRED_FIELDS)):
            assert "actual" in counters
            assert "actual" in known
            assert "actual" not in required

    def test_constants(self):
        assert authority.HARD_ROUND_CAP == pr_gate_module._HARD_ROUND_CAP == 6
        assert authority.HARDCAP_VALUES == pr_gate_module._HARDCAP_VALUES == {"yes", "no"}
        assert authority.BUDGET_VALUES == pr_gate_module._BUDGET_VALUES == {"ok", "exhausted@3"}
        # The mirror spells the c3 floor and its rounds floor as literals; the
        # authority names them. The corpus pins the behaviour (c3=2 refused,
        # rounds=3 with c3=3 refused on both); this pins the names.
        assert authority.POLICY_C3 == 3
        assert authority.MIN_ROUNDS_FOR_C3 == 4

class test_parity:
    # Same body in, same verdict out — and the verdict is the one we expect.
    @pytest.mark.parametrize("name,body,expected", CORPUS, ids = [c[0] for c in CORPUS])
    def test_same_verdict(self, name, body, expected):
        a = authority_verdict(body)
        m = mirror_verdict(body)
        assert a == m, f"{name}: authority={'ok' if a else 'refuse'} mirror={'ok' if m else 'refuse'}"
        assert a == expected, f"{name}: both said {'ok' if a else 'refuse'}, expected {expected}"

    def test_corpus_has_both_verdicts(self):
        # A matrix that only ever refuses proves nothing about acceptance.
        oks = [name for name, _, expected in CORPUS if expected]
        nos = len(CORPUS) - len(oks)
        assert (len(oks) >= 15) and (nos >= 25), (len(oks), nos)

    def test_no_disagreements_on_the_corpus(self):
        assert disagreements() == []

class test_planted_drift_is_caught:
    # The parity matrix is load-bearing: a one-sided edit must be visible. Each
    # test edits the MIRROR only (the way a drifting commit would) and requires
    # the matrix to name the bodies whose verdict flipped.
    def test_actual_removed_from_mirror_is_visible(self, monkeypatch):
        monkeypatch.setattr(pr_gate_module, "_KNOWN_FIELDS", pr_gate_module._KNOWN_FIELDS - {"actual"})
        assert set(disagreements()) == ACTUAL_FLIPS

    def test_refusing_predicate_removed_from_mirror_is_visible(self, monkeypatch):
        # A mirror that never refuses `actual < rounds` is LOOSER than the
        # authority — the one direction its contract forbids. The "alone" body
        # is the one that flips: every other leg passes, so removing this leg
        # leaves the mirror with nothing to say. (MUT:actual-lt-rounds-removed,
        # the real-file form: it reds `test_same_verdict[actual < rounds alone]`
        # and `test_no_disagreements…`; THIS in-band test passes under it — the
        # monkeypatch becomes a no-op — and demonstrates the same loosening here.)
        original = pr_gate_module.body_problems

        def loosened(body: str) -> list[str]:
            return [p for p in original(body) if "< rounds=" not in p]

        monkeypatch.setattr(pr_gate_module, "body_problems", loosened)
        assert disagreements() == ["actual < rounds alone"]

    def test_c3_floor_lowered_on_mirror_is_visible(self, monkeypatch):
        # `if c3 < 3` spelled as `if c3 < 2` on the mirror: the c3=2 body is
        # accepted there and still refused by the authority. Recompiled from
        # the real source so the edit is the one a drifting commit would make.
        original = pr_gate_module.body_problems
        src = inspect.getsource(original).replace("if c3 < 3:", "if c3 < 2:", 1)
        assert "if c3 < 2:" in src, "anchor not found"
        ns = dict(pr_gate_module.__dict__)
        exec(compile(src, pr_gate_module.__file__, "exec"), ns)
        monkeypatch.setattr(pr_gate_module, "body_problems", ns["body_problems"])
        assert disagreements() == ["c3=2"]

class test_the_head_join_key_is_a_declared_asymmetry:
    # (#372) The mirror refuses a c3 record that does not name its head; the  # comment-gate-ok: the refusal message is asserted two lines below
    # authority accepts it. Pinned in both halves of the claim so neither side
    # can move silently: the looseness is not on the mirror (it refuses), and
    # the acceptance is not read as parity (it is declared out of the corpus).
    # Parametrized from the list above, so a further declared divergence is one
    # more tuple rather than a third bespoke class.
    @pytest.mark.parametrize("name,body", HEAD_LESS_C3, ids = [c[0] for c in HEAD_LESS_C3])
    def test_the_authority_accepts_a_head_less_c3_record(self, name, body):
        assert authority_verdict(body) is True, name

    @pytest.mark.parametrize("name,body", HEAD_LESS_C3, ids = [c[0] for c in HEAD_LESS_C3])
    def test_the_mirror_refuses_it_and_names_the_join_key(self, name, body):
        problems = pr_gate_module.body_problems(body)
        assert problems and any("head" in p for p in problems), (name, problems)

class test_mirror_is_never_looser:
    # The declared asymmetry, pinned in its allowed direction: authority accepts,
    # mirror refuses, and the refusal names the fence. If the authority ever
    # starts refusing these too, the asymmetry closes and this test says so.
    @pytest.mark.parametrize("name,body", STRICTER_ON_MIRROR, ids = [c[0] for c in STRICTER_ON_MIRROR])
    def test_the_mirror_refuses_what_the_authority_ignores(self, name, body):
        assert authority_verdict(body) is True, name
        problems = pr_gate_module.body_problems(body)
        # Two refusals, one family: a closed fence "hides" a record, an unclosed one
        # "never closes"; both are the mirror refusing what the authority ignores
        # (MUT:mirror-loosened-fenced, M10: reds the two closed-fence bodies; this
        # unclosed one keeps refusing).
        assert problems and any(("fenced" in p) or ("never closes" in p) for p in problems), (name, problems)
