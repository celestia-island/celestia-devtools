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
design on one class of body — a real prose record with a fenced ``verify:``
sample beside it (MUT:mirror-loosened-fenced — deleting the mirror's fenced
branch reds exactly the two closed-fence bodies of that assertion; run as a
real-file mutation, PR body M10): the authority ignores the fence, the merge chain refuses the
body ("a verify record hides inside a fenced block"; pinned on the mirror's own
side in test_pr_gate.py). The mirror may be stricter, never looser, so that
asymmetry is declared below (``STRICTER_ON_MIRROR``) and asserted in its one
allowed direction rather than papered over by a corpus that never meets it.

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

def rec(**kw) -> str:
    # A well-formed record with overrides; extra keys ride as ` key=value`.
    kw.setdefault("r", 4)
    kw.setdefault("c", 3)
    kw.setdefault("hc", "no")
    kw.setdefault("b", "ok")
    tail = "".join(f" {k}={v}" for k, v in kw.items() if k not in {"r", "c", "hc", "b"})
    return f"verify: {R.format(**kw)}{tail}"

CORPUS: list[tuple[str, str, bool]] = []
# accepting shapes
CORPUS.append(("plain c3=3", BASE + rec(c3 = 3), True))
CORPUS.append(("c3=4 stronger", BASE + rec(r = 5, c = 4, c3 = 4), True))
CORPUS.append(("structural exemption (doc lane)", BASE + NO_C3.format(c = 1, g = 1, s0 = 0, s1 = 0), True))
CORPUS.append(("hardcap with overtime", BASE + rec(r = 6, c = 3, hc = "yes", b = "exhausted@3", c3 = 3), True))
CORPUS.append(("post-cap under hardcap", BASE + "verify: rounds=6 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=yes budget=ok post-cap=1 c3=3", True))
CORPUS.append(("actual over cap under hardcap", BASE + rec(r = 6, c = 3, hc = "yes", c3 = 3, actual = 13), True))
CORPUS.append(("actual == rounds", BASE + rec(c3 = 3, actual = 4), True))
CORPUS.append(("actual == clean+1", BASE + rec(c = 3, actual = 4), True))
CORPUS.append(("actual == c3+1", BASE + rec(c3 = 3, actual = 4), True))
CORPUS.append(("actual == cap without hardcap", BASE + rec(r = 4, c = 3, c3 = 3, actual = 6), True))
CORPUS.append(("actual == cap+1 under hardcap", BASE + rec(r = 6, c = 3, hc = "yes", c3 = 3, actual = 7), True))
CORPUS.append(("gates split + hardware", BASE + rec(c3 = 3) + " gates-behavior=3 gates-static=2 hardware=node-ci-2", True))
CORPUS.append(("decorated record", BASE + "**verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3**", True))
CORPUS.append(("whole-line backticks", BASE + "`verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3`", True))
CORPUS.append(("uppercase keys and values", BASE + "verify: Rounds=4 Clean=3 S0=0 S1=0 S2=0 S3=0 Gates=1 HardCap=NO Budget=OK PostCap=0 C3=3", True))
CORPUS.append(("list-item record", BASE + "- verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3", True))
CORPUS.append(("CJK alias and full-width colon", BASE + "合计：rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3", True))
CORPUS.append(("trailing CJK parenthesis", BASE + "verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=1 hardcap=no budget=ok post-cap=0 c3=3（见 #1234）", True))
CORPUS.append(("record only, no prose", rec(c3 = 3), True))
# required fields, one at a time
CORPUS.append(("missing rounds", BASE + rec(c3 = 3).replace("rounds=4 ", "", 1), False))
CORPUS.append(("missing clean", BASE + rec(c3 = 3).replace("clean=3 ", "", 1), False))
CORPUS.append(("missing s0", BASE + rec(c3 = 3).replace("S0=0 ", "", 1), False))
CORPUS.append(("missing s1", BASE + rec(c3 = 3).replace("S1=0 ", "", 1), False))
CORPUS.append(("missing s2", BASE + rec(c3 = 3).replace("S2=0 ", "", 1), False))
CORPUS.append(("missing s3", BASE + rec(c3 = 3).replace("S3=0 ", "", 1), False))
# 2026-12-04: hardcap is legacy-optional — BOTH sides must accept its absence.
CORPUS.append(("missing hardcap", BASE + rec(c3 = 3).replace("hardcap=no ", "", 1), True))
# vocabulary and value shapes
CORPUS.append(("unknown field", BASE + rec(c3 = 3) + " rounds_actual=13", False))
CORPUS.append(("non-integer counter", BASE + rec(c3 = 3).replace("c3=3", "c3=3x"), False))
CORPUS.append(("float counter", BASE + rec(c3 = 3, actual = "1.5"), False))
CORPUS.append(("hardcap enum", BASE + rec(c3 = 3, hc = "maybe"), False))
CORPUS.append(("budget enum", BASE + rec(c3 = 3, b = "exhausted"), False))
CORPUS.append(("hardware shape", BASE + rec(c3 = 3) + " hardware=Node_CI", False))
# arithmetic predicates, refusing side
CORPUS.append(("rounds=0", BASE + rec(r = 0, c = 0, c3 = 0), False))
# 2026-12-04: no round cap — rounds=7 is legal on both sides now.
CORPUS.append(("rounds over old cap", BASE + rec(r = 35, c = 3, c3 = 3), True))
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
# 2026-12-04: actual has no ceiling either.
CORPUS.append(("actual over old cap without hardcap", BASE + rec(c3 = 3, actual = 35), True))
# 2026-12-04 parallel lane: THREE reviewers on one SHA make rounds == c3 legal,
# but only with clean >= c3 and exactly one each of kinds 1/2/3. These bodies are
# the matrix's coverage of that lane — without them a one-sided edit deleting
# either gate was invisible to parity (found by the mutation round).
PAR = BASE.replace("hardcap=no ", "")
CORPUS.append(("parallel batch, rounds == c3", PAR + "verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=1 parallel=3 parallel-kinds=123 gates=2 c3=3", True))
CORPUS.append(("parallel batch, dirty history", PAR + "verify: rounds=3 clean=0 S0=1 S1=2 S2=9 S3=4 parallel=3 parallel-kinds=123 gates=1 c3=3", False))
CORPUS.append(("parallel batch, two kinds only", PAR + "verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=1 parallel=3 parallel-kinds=12 gates=2 c3=3", False))
CORPUS.append(("parallel batch, a kind repeated", PAR + "verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=1 parallel=3 parallel-kinds=133 gates=2 c3=3", False))
CORPUS.append(("parallel batch, comma-spelled kinds", PAR + "verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=1 parallel=3 parallel-kinds=1,2,3 gates=2 c3=3", False))
CORPUS.append(("parallel batch, four reviewers", PAR + "verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=1 parallel=4 parallel-kinds=1234 gates=3 c3=3", False))
CORPUS.append(("parallel batch, four reviewers over four clean rounds", PAR + "verify: rounds=4 clean=4 S0=0 S1=0 S2=0 S3=0 parallel=4 parallel-kinds=1234 gates=2 c3=3", False))
# The c3>=4 boundary: over-delivery is legitimate, but the serial arithmetic
# still needs one more round than the streak. Neither side may drift here.
CORPUS.append(("c3=4 with rounds=c3 (serial)", PAR + "verify: rounds=4 clean=4 S0=0 S1=0 S2=0 S3=0 gates=2 c3=4", False))
# R32/R33: the parallel lane's boundary rows — without these, 12 one-sided
# edits (batch-size loosened/deleted, kinds loosened/deleted, on either side)
# survive the matrix.
CORPUS.append(("parallel batch, fourth reviewer refused by batch size", PAR + "verify: rounds=4 clean=3 S0=0 S1=0 S2=0 S3=0 gates=2 parallel=4 parallel-kinds=123 c3=3", False))
CORPUS.append(("parallel batch, c3=4 with rounds=4 (over-delivery)", PAR + "verify: rounds=4 clean=4 S0=0 S1=0 S2=0 S3=0 gates=2 parallel=3 parallel-kinds=123 c3=4", True))
CORPUS.append(("parallel batch, fourth kind refused", PAR + "verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=0 gates=2 parallel=3 parallel-kinds=1234 c3=3", False))
# The structural-exemption lane (no c3) is also a live shape for rule changes.
CORPUS.append(("structural lane, no c3", PAR + "verify: rounds=2 clean=0 S0=0 S1=0 S2=0 S3=0 gates=6 hardcap=no", False))
CORPUS.append(("c3=4 with rounds=c3 (parallel)", PAR + "verify: rounds=4 clean=4 S0=0 S1=0 S2=0 S3=0 gates=2 parallel=3 parallel-kinds=123 c3=4", True))
CORPUS.append(("parallel batch, rounds == c3 without kinds", PAR + "verify: rounds=3 clean=3 S0=0 S1=0 S2=0 S3=1 parallel=3 gates=2 c3=3", False))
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
#: 2026-12-04: the cap is gone, so the newly-accepted "actual over old cap
#: without hardcap" body (actual=35) joins the flips; the two "cap" bodies that
#: only ever exercised the deleted ceiling rule keep their verdicts.
ACTUAL_FLIPS = {"actual over cap under hardcap", "actual == rounds", "actual == clean+1", "actual == c3+1", "actual == cap without hardcap", "actual == cap+1 under hardcap", "actual over old cap without hardcap"}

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
