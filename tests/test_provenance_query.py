"""provenance: parsing one node's reply into rows."""
from __future__ import annotations
import inspect
import json
import re
import subprocess
from celestia_devtools.deploy import provenance as p
from celestia_devtools.deploy.provenance import _render, parse_node, service_record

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
    # survived (review q-c). The real fleet is lopsided the same way, and a
    # fixture that states the fleet's exact numbers would go stale; asymmetry
    # is the property under test, not the counts.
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
    # mutation 3). Two files against one silent keeps them apart. MUT:silent-as-files
    rows = [("2", service_record("a", "1", "a", "master:abc1234", "commit", "t")), ("2", service_record("b", "2", "b", "master:def5678", "commit", "t")), ("2", service_record("c", "3", "c", "AAAA==", "file", "t")), ("2", service_record("d", "4", "d", "BBBB==", "file", "t")), ("3", service_record("e", "", "", "", "none", ""))]
    text = _render(rows)

    assert "2 a file hash" in text
    assert "1 did not answer" in text

def test_readme_worthy_defaults_and_guards(monkeypatch) -> None:
    # Three behaviours nothing exercised until review q2-b (mutations 4, 5,
    # 6): the guard that refuses a node with no address, the default node
    # list, and the node prefix in the JSON view.
    monkeypatch.delenv("NODE_9_HOST", raising = False)
    monkeypatch.delenv("NODE_9_USER", raising = False)
    assert p._ssh("9") is None, "a node with no address must not be dialled"

    asked = []
    monkeypatch.setattr(p, "collect", lambda node, timeout = 0: asked.append(node) or [])
    p.main(["--json"])
    assert asked == ["2", "3"], "no argument means both deploy nodes"

    payload = p._json_rows([("2", p.service_record("a", "1", "a", "master:abc1234", "commit", "t"))])
    assert payload[0]["node"] == "node-2"

def test_the_columns_line_up_when_a_unit_name_is_long() -> None:
    # A fixed width shifted everything after a long unit name; the longest is
    # 44 characters today. Nothing asserted the layout, so the width could be
    # pinned back to a constant and stay green (review q3-b, mutation 3).
    long_unit = "facility_sim@1509-pem-electrolyzer-c.service"
    # MUT:ident-width-pinned-27
    # Identities as long as the real ones, measured off the fleet: a file
    # digest arrives as 56 characters (base32 of the SHA-256, `====` padding)
    # and a family line as 14 (`master:` plus seven hex). A width pinned below
    # 56 leaves the long identity unpadded, so every column after it shifts.
    # 56 characters, the length the fleet actually reports.
    long_id = "OLETI2TWHCWC7WAL4IRG2CGFWPUT5KM4VF6EHUADTWKDS42CZJSA===="
    rows = [("2", service_record(long_unit, "1", "svc-a", long_id, "file", "2026-12-12 05:47:53")), ("3", service_record("short.service", "2", "svc-b", "master:abc1234", "commit", "2026-12-12 06:35:31"))]

    lines = _render(rows).splitlines()
    head = lines[0]
    body = [ln for ln in lines if ln.startswith("node-")]

    assert len(body) == 2
    # Anchor on a token that appears in every row: the identity must begin at
    # the same column in the header and in both rows.
    identity_col = head.index("identity")
    built_col = head.index("built")

    for line, want, built in zip(body, [long_id, "master:abc1234"], ["2026-12-12 05:47:53", "2026-12-12 06:35:31"], strict = True):
        assert line.index(want) == identity_col, (line, identity_col)
        assert line.index(built) == built_col, (line, built_col)

def test_a_node_with_a_host_but_no_user_is_refused(monkeypatch) -> None:
    # The guard needs both. Checking only HOST would dial "@host"
    # (review q3-b, mutation 5).
    monkeypatch.setenv("NODE_7_HOST", "example.invalid")
    monkeypatch.delenv("NODE_7_USER", raising = False)

    assert p._ssh("7") is None

def test_the_exit_code_says_whether_anything_answered(monkeypatch) -> None:
    # A tracker scripts this: "nothing answered" must not exit 0, or a total
    # rollout failure reads as success. Nothing asserted the code, so
    # inverting it was invisible. MUT:return-code-inverted
    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: [])
    assert p.main(["--json"]) == 1

    found = [p.service_record("a.service", "1", "a", "master:abc1234", "commit", "t")]
    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: found[:1])
    assert p.main(["--json"]) == 0

    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: [])
    assert p.main([]) == 1, "the table mode reports the same thing"

    # And the non-empty table mode exits 0: asserting only the empty case let
    # a table branch that always returned 1 stay green (review q6-c).
    # MUT:table-mode-always-returns-1
    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: found[:1])
    assert p.main([]) == 0, "a table with rows is a success"

    # MUT:all-silent-exits-zero
    # Rows alone are not success: a fleet where every unit is silent reports
    # one "none" row each, and that is an outage, not an answer.
    silent = [p.service_record("a.service", "", "", "", "none", "")]
    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: silent[:1])
    assert p.main([]) == 1, "all-silent is a failure even though rows exist"
    assert p.main(["--json"]) == 1

def test_whitespace_around_a_node_address_is_stripped(monkeypatch) -> None:
    # An address pasted out of a dotenv with a trailing newline used to become
    # "ssh user@ host". Nothing exercised the positive path of _ssh, so it
    # survived. MUT:host-strip
    monkeypatch.setenv("NODE_8_HOST", "  example.invalid\n")
    monkeypatch.setenv("NODE_8_USER", " lab ")

    assert p._ssh("8") == ("example.invalid", "lab")

def test_main_prints_json_or_a_table_as_asked(monkeypatch, capsys) -> None:
    # Nothing looked at what main() printed, so a main that ignored --json
    # and always printed the table was invisible (review q7-b, mutation 3).
    # MUT:main-ignores-json
    rows = [("2", service_record("a.service", "40497", "erp", "master:abc1234", "commit", "2026-12-09 15:02:01"))]
    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: [r[1] for r in rows])

    assert p.main(["2", "--json"]) == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload[0]["unit"] == "a.service"
    assert payload[0]["node"] == "node-2"

    assert p.main(["2"]) == 0
    table = capsys.readouterr().out
    assert ("master:abc1234" in table) and ("a.service" in table)
    assert not table.lstrip().startswith("["), "the table mode must not print JSON"

def test_the_build_time_travels_from_the_endpoint_to_the_table() -> None:
    # MUT:compile-time-dropped: compile_time was read and carried but never asserted, so dropping it
    # was invisible (review q7-b, mutation 1).
    stamp = "2026-12-09 15:02:01"
    out = _line("erp-org.service", [{"name": "erp", "hash": "master:abc1234", "compile_time": stamp}])

    rows = parse_node(out)

    assert rows[0].compile_time == stamp
    assert stamp in _render([("3", rows[0])])

def test_a_body_that_is_not_a_list_is_no_answer_not_a_crash() -> None:
    # REMOTE only forwards a body that starts with "[", so this shape cannot
    # arrive from a node today; it is the parser's contract, and a dict body
    # must land on the same "no answer" row as anything else that is not a
    # list (review q7-b, mutation 6). MUT:entries-dict-skipped
    line = json.dumps({"unit": "odd.service", "port": "1", "body": '{"name": "x"}'})

    rows = parse_node(line)

    assert len(rows) == 1
    assert rows[0].unit == "odd.service"
    assert rows[0].kind == "none"

def test_a_colon_is_a_commit_and_a_digest_is_not() -> None:
    # The classification is one test: a colon. A base32 digest has none.
    # comment-gate-ok: contract statement about the classifier, not a caught mutation; no real input can separate the two forms.
    out = _line("a.service", [{"name": "a", "hash": "master:abc1234"}, {"name": "b", "hash": "PB4HQ6DYPB4A===="}])

    assert [r.kind for r in parse_node(out)] == ["commit", "file"]

def test_the_node_arguments_are_honoured_and_the_timeout_is_real(monkeypatch) -> None:
    # MUT:node-args-ignored: a main that threw its arguments away and asked
    # both nodes regardless was invisible, because every case passed no node
    # or only looked at the exit code (review q8-b).
    # Read the real default before the stub replaces the function: the stub
    # has a default of its own, and reading that back says nothing about
    # what a real run gets.
    real_budget = inspect.signature(p.collect).parameters["timeout"].default
    asked = []
    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: asked.append((node, timeout)) or [])

    assert p.main(["3"]) == 1
    assert [n for n, _ in asked] == ["3"], "the node named on the command line is the node asked"

    # MUT:collect-timeout-one-second: collect hands ssh its own budget, which
    # is the difference between a slow node and a hung one. main does not pass
    # one, so the default is what a real run gets; read it off the signature.
    assert real_budget >= 60

def test_collect_dials_the_node_with_a_real_budget_and_reads_its_lines(monkeypatch) -> None:
    # MUT:collect-returns-early: collect itself had no test; a body that
    # skipped ssh, or that passed ssh a one-second budget, was invisible
    # (review q9-c). A stub stands in for subprocess.run and records the call.
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        body = json.dumps([{"name": "a", "hash": "master:abc1234"}])
        line = json.dumps({"unit": "a.service", "port": "1", "body": body}) + "\n"
        return subprocess.CompletedProcess(argv, 0, line, "")

    monkeypatch.setattr(p.subprocess, 'run', fake_run)
    monkeypatch.setenv('NODE_4_HOST', 'h')
    monkeypatch.setenv('NODE_4_USER', 'u')

    rows = p.collect("4")

    assert [r.identity for r in rows] == ["master:abc1234"]
    argv, kw = calls[0]
    assert argv[-2:] == ["u@h", "bash -s"], "dials the node the environment names"
    # The whole call, as one picture. Review rounds 10 and 11 each found
    # another argument the stub had been silently ignoring (capture_output,
    # text, ConnectTimeout), and there is always one more; so the keyword
    # arguments are compared whole rather than one at a time.
    # MUT:collect-connect-timeout-one-second MUT:collect-uncaptured-output
    # MUT:collect-text-mode-off MUT:collect-extra-or-missing-kwarg
    assert argv == ["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", "u@h", "bash -s"]
    assert set(kw) == {"input", "capture_output", "text", "timeout"}, kw
    assert kw["input"] == p.REMOTE, "the script is fed on stdin, not interpolated"
    assert (kw["capture_output"] is True) and (kw["text"] is True)
    # Exactly 180: a slow node takes a while, and the whole point of the
    # budget is that it is not trimmed to something a tracker would rather
    # wait. MUT:collect-timeout-trimmed
    assert kw["timeout"] == 180, "ssh gets the full budget, not a trimmed one"

def test_a_failed_ssh_call_is_reported_not_swallowed(monkeypatch, capsys) -> None:
    # MUT:collect-ignores-ssh-exit: a non-zero ssh exit means the node did not
    # answer; the error goes to stderr and the row is absent, not invented.
    # The stdout carries a well-formed line on purpose: a connection that died
    # halfway has already printed some, and parsing them anyway would turn a
    # failed node into a success. An earlier cut returned "" here, and dropping
    # the early return was invisible because parse_node("") is [] as well.
    half = json.dumps({"unit": "a.service", "port": "1", "body": json.dumps([{"name": "a", "hash": "master:abc1234"}])}) + "\n"

    def failed(argv, **kw):
        return subprocess.CompletedProcess(argv, 255, half, "ssh: connect to host x: Connection refused")

    monkeypatch.setattr(p.subprocess, 'run', failed)
    monkeypatch.setenv('NODE_5_HOST', 'h')
    monkeypatch.setenv('NODE_5_USER', 'u')

    assert p.collect("5") == []
    assert "Connection refused" in capsys.readouterr().err

def test_the_pid_match_is_exact_and_a_broken_inner_body_is_no_answer() -> None:
    # MUT:remote-pid-prefix-match: `pid=12,` must not also match pid=123. The
    # comma is what makes it exact. Checked on the script text itself: the
    # remote stub's grep would need two listeners of neighbouring pids to show
    # it, and this is the same fact stated where the pattern is written.
    # MUT:inner-body-broken-json: a body that is not JSON is no answer, not a crash.
    assert re.search(r"pid=\$pid,", p.REMOTE), "the pid match must end at the comma"
    line = json.dumps({"unit": "x.service", "port": "1", "body": "[not json"})
    assert [r.kind for r in parse_node(line)] == ["none"]

def test_one_answering_program_is_enough_and_silence_does_not_veto(monkeypatch) -> None:
    # MUT:answered-needs-all: with `all`, one silent unit among thirty makes
    # the whole run a failure; the contract is "something answered".
    mixed = [p.service_record("a.service", "1", "a", "master:abc1234", "commit", "t"), p.service_record("b.service", "", "", "", "none", "")]
    monkeypatch.setattr(p, 'collect', lambda node, timeout = 0: mixed)

    assert p.main(["2"]) == 0, "one real answer among silence is still an answer"

def test_a_nameless_unit_is_dropped_and_the_ssh_call_cannot_prompt(monkeypatch) -> None:
    # MUT:nameless-unit-kept: a row with no unit name is dropped, not reported
    # under "". MUT:ssh-batchmode-dropped: without BatchMode=yes a dead key
    # makes ssh prompt for a password, and a tracker hangs on the prompt.
    assert parse_node(json.dumps({"unit": "", "port": "1", "body": "[]"})) == []

    seen = []

    def fake_run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(p.subprocess, 'run', fake_run)
    monkeypatch.setenv('NODE_6_HOST', 'h')
    monkeypatch.setenv('NODE_6_USER', 'u')
    p.collect("6")
    assert "BatchMode=yes" in seen[0], seen[0]

def test_a_node_with_no_address_never_reaches_subprocess(monkeypatch) -> None:
    # MUT:collect-dials-without-target: dropping the guard made collect call
    # subprocess with a bare "@" and hang on a name that cannot resolve.
    called = []
    monkeypatch.setattr(p.subprocess, 'run', lambda *a, **k: called.append(a))
    monkeypatch.delenv('NODE_9_HOST', raising = False)
    monkeypatch.delenv('NODE_9_USER', raising = False)

    assert p.collect("9") == []
    assert called == [], "no address means no dial"

def test_a_line_that_is_json_but_not_an_object_is_ignored() -> None:
    # MUT:non-object-line-parses: `[1]` and `"x"` decode fine and then die on
    # .get; the brace guard is what keeps them out. MUT:non-dict-entry-crashes:
    # an entry that is not an object is skipped, and its siblings still report.
    assert parse_node('[1]') == []
    assert parse_node('"x"') == []
    assert parse_node('null') == []

    inner = json.dumps([None, 1, {"name": "b", "hash": "master:abc1234"}])
    line = json.dumps({"unit": "a.service", "port": "1", "body": inner})
    rows = parse_node(line)

    assert [(r.name, r.identity) for r in rows] == [("b", "master:abc1234")], rows

def test_a_node_with_a_user_but_no_host_is_refused(monkeypatch) -> None:
    # MUT:ssh-host-not-required: checking only the user made the guard dial
    # "user@" for a node with no address (review q12-a).
    monkeypatch.setenv('NODE_7_USER', 'lab')
    monkeypatch.delenv('NODE_7_HOST', raising = False)

    assert p._ssh("7") is None

def test_a_silent_fleet_still_lays_out_as_a_table() -> None:
    # MUT:no-answer-label-dropped: with every row silent the identity column
    # is sized from "(no answer)"; without the label it is sized from "" and
    # the heading runs into the next column.
    rows = [("3", service_record("a.service", "", "", "", "none", "")), ("3", service_record("b.service", "", "", "", "none", ""))]
    text = _render(rows)

    head, *body = text.splitlines()
    col = head.index('identity')
    built_col = head.index('built')

    rows = [ln for ln in body if ln.startswith('node-')]
    assert all(line.index('(no answer)') == col for line in rows), text
    # And the next column does not slide under it: the width is sized from
    # the label, so the heading's 'built' sits past every row's label.
    # MUT:no-answer-label-dropped
    assert all((line.index('(no answer)') + len('(no answer)')) <= built_col for line in rows), text
