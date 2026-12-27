# py-style-ok-file: imports-at-top: tests run against a src checkout (sys.path.insert must precede the package import)
"""Tests for celestia_devtools.lint.test_boundary."""

from __future__ import annotations
import subprocess
import sys
import pytest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from celestia_devtools.lint import test_boundary  # noqa: E402

FIX = "diff --git a/x.test.ts b/x.test.ts\nindex 0..1 100644\n--- a/x.test.ts\n+++ b/x.test.ts\n@@ -1,3 +1,2 @@\n"

def judge(body: str):
    return test_boundary.judge(*test_boundary.scan_diff(FIX + body))

def test_the_incident_shape_is_refused():
    problems = judge("-  it(\"keeps the gap\", () => {\n   const x = 1;\n-  });\n")
    assert (len(problems) == 1) and ("net -1" in problems[0])

def test_a_mut_titled_neighbour_is_still_refused():
    # The anchor is the pin's LABEL (526 such titles in chest), not a
    # retirement note; honouring it would wave through the incident.
    problems = judge("-  it(\"MUT:page-switches-set — keeps the gap\", () => {})\n")
    assert len(problems) == 1

def test_explicit_retirement_releases():
    assert judge("+// tests-retired: x.test.ts — view retired (#3400)\n-  it(\"a\", () => {})\n") == []

def test_minus_line_waiver_releases_nothing():
    assert len(judge("-// tests-retired: x.test.ts — old\n-  it(\"a\", () => {})\n")) == 1

def test_context_line_waiver_releases_nothing():
    assert len(judge(" // tests-retired: x.test.ts — ctx\n-  it(\"a\", () => {})\n")) == 1

def test_reasonless_waiver_releases_nothing():
    assert len(judge("+// tests-retired: x.test.ts\n-  it(\"a\", () => {})\n")) == 1

def test_waiver_path_is_exact_not_suffix():
    d = FIX + "+// tests-retired: x.test.ts — gone\n-  it(\"a\", () => {})\n" + FIX.replace("x.test.ts", "y.test.ts") + "-  it(\"b\", () => {})\n"
    problems = test_boundary.judge(*test_boundary.scan_diff(d))
    assert (len(problems) == 1) and ("y.test.ts" in problems[0])

def test_rename_keeps_the_count():
    assert judge("-  it(\"a\", () => {})\n+  it(\"a renamed\", () => {})\n") == []

def test_whole_file_deletion_is_not_a_loss():
    d = "diff --git a/old.test.ts b/old.test.ts\ndeleted file mode 100644\n--- a/old.test.ts\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    assert test_boundary.judge(*test_boundary.scan_diff(d)) == []

def test_non_test_files_are_ignored():
    d = "diff --git a/src/x.ts b/src/x.ts\n--- a/src/x.ts\n+++ b/src/x.ts\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    assert test_boundary.scan_diff(d)[0] == {}

def test_each_describe_only_await_forms_count():
    losses, _, _ = test_boundary.scan_diff(FIX + "-  it.each([1])(\"a\", (n) => {})\n-  describe(\"b\", () => {})\n-  test.only(\"c\", () => {})\n-  await it(\"d\", async () => {})\n")
    assert losses["x.test.ts"].removed == 4

def test_opener_inside_a_string_is_not_counted():
    losses, _, _ = test_boundary.scan_diff(FIX + "-  console.log(\"it( is not a block\");\n")
    assert losses == {}

def test_quoted_path_with_a_space_is_seen():
    d = 'diff --git "a/x y.test.ts" "b/x y.test.ts"\n--- "a/x y.test.ts"\t2026-01-01\n+++ "b/x y.test.ts"\t2026-01-01\n@@ -1,1 +0,0 @@\n-  it("a", () => {})\n'
    problems = test_boundary.judge(*test_boundary.scan_diff(d))
    assert (len(problems) == 1) and ("x y.test.ts" in problems[0])

def test_rename_out_of_test_land_still_shows_the_loss():
    d = 'diff --git a/x.test.ts b/docs.md\nsimilarity index 80%\nrename from x.test.ts\nrename to docs.md\n--- a/x.test.ts\n+++ b/docs.md\n@@ -1,2 +0,0 @@\n-  it("a", () => {})\n-  it("b", () => {})\n'
    problems = test_boundary.judge(*test_boundary.scan_diff(d))
    assert (len(problems) == 1) and ("x.test.ts" in problems[0]) and ("net -2" in problems[0])

def test_default_base_falls_back_without_origin_head(tmp_path):
    # `git rev-parse --abbrev-ref origin/HEAD` prints the name and exits 128
    # when the ref is missing, so the old `.stdout or fallback` never fired
    # (MUT:symbolic-ref-branch);
    # a symbolic-ref query answers the question and the trunk list is probed.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check = True)
    empty = subprocess.run(["git", "-C", str(tmp_path), "mktree"], stdin = subprocess.DEVNULL, capture_output = True, text = True, check = True).stdout.strip()
    subprocess.run(["git", "-C", str(tmp_path), "update-ref", "refs/remotes/origin/master", empty], check = True)
    assert test_boundary.default_base(cwd = tmp_path) == "origin/master"

def test_default_base_prefers_the_symbolic_origin_head(tmp_path):
    # The main path: `origin/HEAD` present resolves through the symbolic
    # ref (the mutation lane found only the fallback branch was pinned).
    subprocess.run(["git", "init", "-q", "--initial-branch=trunk", str(tmp_path)], check = True)
    empty = subprocess.run(["git", "-C", str(tmp_path), "mktree"], stdin = subprocess.DEVNULL, capture_output = True, text = True, check = True).stdout.strip()
    subprocess.run(["git", "-C", str(tmp_path), "update-ref", "refs/remotes/origin/trunk", empty], check = True)
    subprocess.run(["git", "-C", str(tmp_path), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk"], check = True)
    assert test_boundary.default_base(cwd = tmp_path) == "refs/remotes/origin/trunk"

def test_judge_requires_the_problems_list():
    # The cannot-judge refusals ride the third argument; a 2-arg default once
    # dropped them silently. The signature makes that impossible.
    with pytest.raises(TypeError):
        test_boundary.judge({}, {})  # type: ignore[call-arg]

def test_selftest_command_exits_zero():
    assert test_boundary.main(["--selftest"]) == 0

def test_rename_between_test_paths_is_one_file():
    # a.test.ts -> b.test.ts with an edited title: one file under its new name.
    d = 'diff --git a/a.test.ts b/b.test.ts\nsimilarity index 90%\nrename from a.test.ts\nrename to b.test.ts\n--- a/a.test.ts\n+++ b/b.test.ts\n@@ -1,1 +1,1 @@\n-  it("old title", () => {})\n+  it("new title", () => {})\n'
    assert test_boundary.judge(*test_boundary.scan_diff(d)) == []

def test_a_release_spelled_in_code_releases_nothing():
    # A string literal or a test title that happens to carry the marker is code.
    body = '+  const NOTE = "tests-retired: x.test.ts — retired";\n-  it("a", () => {})\n'
    assert len(judge(body)) == 1
    body = '+  describe("tests-retired: x.test.ts — retired", () => {})\n-  it("a", () => {})\n-  it("b", () => {})\n'
    # (a describe that carries the marker is an opener, not a release; the
    # net is -1 and nothing releases it)
    assert len(judge(body)) == 1

def test_combined_diff_is_refused_not_misparsed():
    d = 'diff --cc x.test.ts\nindex 0..1\n@@@ -1,1 -1,1 +1,0 @@\n-  it("a", () => {})\n'
    _, _, problems = test_boundary.scan_diff(d)
    # ONE verdict, prefixed: the per-file walk is skipped for a combined diff.
    assert problems == [test_boundary._COMBINED]
    assert problems[0].startswith("test-boundary: ")

def test_binary_test_file_is_left_to_comment_gate():
    # comment_gate refuses a binary test file and offers its body waiver
    # (test_pr_gate round 18 pins that path); this gate counts text openers,
    # of which a binary file has none, and must not block that waiver.
    d = 'diff --git a/x.test.ts b/x.test.ts\nindex 0..1 100644\nBinary files a/x.test.ts and b/x.test.ts differ\n'
    losses, retired, problems = test_boundary.scan_diff(d)
    assert (problems == []) and (losses == {}) and (retired == {})

def test_a_path_with_a_space_can_be_released():
    d = 'diff --git "a/x y.test.ts" "b/x y.test.ts"\n--- "a/x y.test.ts"\t2026-01-01\n+++ "b/x y.test.ts"\t2026-01-01\n@@ -1,1 +0,0 @@\n+// tests-retired: x y.test.ts — moved\n-  it("a", () => {})\n'
    assert test_boundary.judge(*test_boundary.scan_diff(d)) == []

def test_a_hyphenated_path_can_be_released():
    # The ASCII hyphen separator must be spaced; otherwise the path group
    # stops at the first `-` INSIDE the path (`old-pin.test.ts` -> `old`).
    fix = FIX.replace("x.test.ts", "old-pin.test.ts")
    body = "+// tests-retired: old-pin.test.ts — gone\n-  it(\"a\", () => {})\n"
    assert test_boundary.judge(*test_boundary.scan_diff(fix + body)) == []
    body = "+// tests-retired: old-pin.test.ts - gone\n-  it(\"a\", () => {})\n"
    losses, retired, _ = test_boundary.scan_diff(fix + body)
    assert (retired == {"old-pin.test.ts": "gone"}) and (test_boundary.judge(losses, retired, []) == [])
