"""provenance: parsing one node's reply into rows."""
from __future__ import annotations
import json
from celestia_devtools.deploy.provenance import service_record, _render, parse_node

def _line(unit: str, entries: list[dict] | None) -> str:
    body = json.dumps(entries) if entries is not None else ""
    return json.dumps({"unit": unit, "port": "40497", "body": body})

def test_a_family_identity_is_a_commit_and_a_digest_is_not() -> None:
    out = "\n".join([_line("evernight.service", [{"name": "evernight", "hash": "master:68bcfbb", "compile_time": "t"}]), _line("erp-org.service", [{"name": "erp", "hash": "QGHVEXGFBNOJQ2OUBPOH3R==", "compile_time": "t"}])])
    rows = parse_node(out)
    assert [r.kind for r in rows] == ["commit", "file"]
    assert rows[0].identity == "master:68bcfbb"
    assert rows[0].name == "evernight"

def test_a_unit_that_answered_nothing_is_reported_not_dropped() -> None:
    # A deploy that half-worked must not look complete: the silent unit is a
    # row, not an omission.
    rows = parse_node(_line("scepter.service", None))
    assert len(rows) == 1
    assert rows[0].kind == "none"
    assert rows[0].unit == "scepter.service"

def test_noise_and_broken_json_are_ignored() -> None:
    out = "\n".join(["sudo: a password is required", "{not json", _line("a.service", [{"name": "a", "hash": "master:abc1234"}])])
    rows = parse_node(out)
    assert len(rows) == 1
    assert rows[0].unit == "a.service"

def test_one_unit_supervising_several_programs_yields_a_row_each() -> None:
    out = _line("multi.service", [{"name": "one", "hash": "master:aaaaaaa"}, {"name": "two", "hash": "master:bbbbbbb"}])
    rows = parse_node(out)
    assert [r.name for r in rows] == ["one", "two"]

def test_the_table_counts_commits_files_and_silence() -> None:
    # Two commits against one file hash on purpose: with 1 and 1, swapping
    # the two counters in _render produced the same string and the mutation
    # survived (review q-c). The real fleet is 5 commits to 14 file hashes, so
    # an asymmetric fixture is also the honest one.
    rows = [("2", service_record("a.service", "1", "a", "master:abc1234", "commit", "t1")), ("2", service_record("b.service", "2", "b", "master:def5678", "commit", "t2")), ("2", service_record("c.service", "3", "c", "AAAA==", "file", "t3")), ("3", service_record("d.service", "", "", "", "none", ""))]
    text = _render(rows)
    assert "2 report a commit" in text
    assert "1 a file hash" in text
    assert "1 did not answer" in text
    assert "(no answer)" in text

def test_an_empty_result_says_so() -> None:
    assert _render([]) == "no supervised units answered"

def test_the_summary_distinguishes_silent_from_hashed() -> None:
    # last time files and silent were both 1.
    # `silent = files` produced the same sentence and survived (review q2-b,
    # mutation 3). Two files against one silent keeps them apart.
    from celestia_devtools.deploy.provenance import _render, service_record

    rows = [("2", service_record("a", "1", "a", "master:abc1234", "commit", "t")), ("2", service_record("b", "2", "b", "master:def5678", "commit", "t")), ("2", service_record("c", "3", "c", "AAAA==", "file", "t")), ("2", service_record("d", "4", "d", "BBBB==", "file", "t")), ("3", service_record("e", "", "", "", "none", ""))]
    text = _render(rows)

    assert "2 a file hash" in text
    assert "1 did not answer" in text

def test_readme_worthy_defaults_and_guards(monkeypatch) -> None:
    # Three behaviours nothing exercised until review q2-b (mutations 4, 5,
    # 6): the guard that refuses a node with no address, the default node
    # list, and the node prefix in the JSON view.
    from celestia_devtools.deploy import provenance as p

    monkeypatch.delenv("NODE_9_HOST", raising = False)
    monkeypatch.delenv("NODE_9_USER", raising = False)
    assert p._ssh("9") is None, "a node with no address must not be dialled"

    asked = []
    monkeypatch.setattr(p, "collect", lambda node, timeout = 0: asked.append(node) or [])
    p.main(["--json"])
    assert asked == ["2", "3"], "no argument means both deploy nodes"

    payload = p._json_rows([("2", p.service_record("a", "1", "a", "master:abc1234", "commit", "t"))])
    assert payload[0]["node"] == "node-2"
