# py-style-ok-file: imports-at-top: tests run against a src checkout (sys.path.insert must precede the package import)
"""Tests for celestia_devtools.lint.test_boundary."""

from __future__ import annotations
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from celestia_devtools.lint import test_boundary  # noqa: E402

FIX = "diff --git a/x.test.ts b/x.test.ts\nindex 0..1 100644\n--- a/x.test.ts\n+++ b/x.test.ts\n@@ -1,3 +1,2 @@\n"

def judge(body: str):
    return test_boundary.judge(*test_boundary.scan_diff(FIX + body))

def test_the_incident_shape_is_refused():
    # One it( gone, nothing added, no anchor: the 2026-12-26 regex that ate
    # the neighbouring 8px-gap pin.
    problems = judge("-  it(\"keeps the gap\", () => {\n   const x = 1;\n-  });\n")
    assert (len(problems) == 1) and ("net -1" in problems[0])

def test_anchored_removal_passes():
    assert judge("-  it(\"old pin\", () => { // MUT:old-pin\n-  });\n") == []

def test_partial_anchor_is_still_refused():
    problems = judge("-  it(\"a\", () => {}) // MUT:a\n-  it(\"b\", () => {})\n")
    assert len(problems) == 1

def test_retired_line_covers_the_path():
    assert judge("+// tests-retired: x.test.ts — view retired (#3400)\n-  it(\"a\", () => {})\n") == []

def test_rename_keeps_the_count():
    assert judge("-  it(\"a\", () => {})\n+  it(\"a renamed\", () => {})\n") == []

def test_whole_file_deletion_is_not_a_loss():
    d = "diff --git a/old.test.ts b/old.test.ts\ndeleted file mode 100644\n--- a/old.test.ts\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    assert test_boundary.judge(*test_boundary.scan_diff(d)) == []

def test_non_test_files_are_ignored():
    d = "diff --git a/src/x.ts b/src/x.ts\n--- a/src/x.ts\n+++ b/src/x.ts\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    losses, _ = test_boundary.scan_diff(d)
    assert losses == {}

def test_each_describe_only_forms_count():
    losses, _ = test_boundary.scan_diff(FIX + "-  it.each([1])(\"a\", (n) => {})\n-  describe(\"b\", () => {})\n-  test.only(\"c\", () => {})\n-  await it(\"d\", async () => {})\n")
    assert losses["x.test.ts"].removed == 4

def test_opener_inside_a_string_is_not_counted():
    # A removed console.log whose text contains `it(` is not a block.
    losses, _ = test_boundary.scan_diff(FIX + "-  console.log(\"it( is not a block\");\n")
    assert losses == {}

def test_selftest_command_exits_zero():
    assert test_boundary.main(["--selftest"]) == 0

def test_quoted_path_with_a_space_is_seen():
    # comment_gate's splitter unquotes `"a/x y.test.ts"`; a naive regex does not.
    d = 'diff --git "a/x y.test.ts" "b/x y.test.ts"\n--- "a/x y.test.ts"\t2026-01-01\n+++ "b/x y.test.ts"\t2026-01-01\n@@ -1,1 +0,0 @@\n-  it("a", () => {})\n'
    problems = test_boundary.judge(*test_boundary.scan_diff(d))
    assert (len(problems) == 1) and ("x y.test.ts" in problems[0])

def test_rename_out_of_test_land_still_shows_the_loss():
    # x.test.ts → docs.md losing its blocks: the old side counts the `-` lines.
    d = 'diff --git a/x.test.ts b/docs.md\nsimilarity index 80%\nrename from x.test.ts\nrename to docs.md\n--- a/x.test.ts\n+++ b/docs.md\n@@ -1,2 +0,0 @@\n-  it("a", () => {})\n-  it("b", () => {})\n'
    problems = test_boundary.judge(*test_boundary.scan_diff(d))
    assert (len(problems) == 1) and ("x.test.ts" in problems[0]) and ("net -2" in problems[0])

def test_a_retired_marker_on_a_minus_line_also_releases():
    # The code scans `+` AND `-` lines for the marker (fail-safe: the author
    # may have replaced a block with its retirement note).
    body = "-// tests-retired: x.test.ts — gone\n-  it(\"a\", () => {})\n"
    assert judge(body) == []

def test_context_lines_do_not_release():
    # A `tests-retired:` that is only CONTEXT (a space prefix) is not read.
    d = FIX + " // tests-retired: x.test.ts — only context\n-  it(\"a\", () => {})\n"
    assert len(test_boundary.judge(*test_boundary.scan_diff(d))) == 1
