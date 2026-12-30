#!/usr/bin/env python3
"""Stage common.just into a repo's gitignored .just/ directory.

``celestia-devtools init`` stages the bundled ``common.just`` into
``.just/celestia-devtools.just`` — a **gitignored** on-demand file, NOT a
committed copy. The repo's justfile pulls it in via an optional import::

    import? "./.just/celestia-devtools.just"

so a fresh clone parses fine before staging, and ``just fetch`` (defined in
each repo's own justfile) restages it. This replaces the former "vendor a
committed copy" model (the gradlew-style per-repo duplicate that drifted).

``init`` also ensures ``/.just/`` is gitignored and installs the commit-msg
hook. Run it once on a fresh checkout, or after upgrading celestia-devtools.

``--check`` is the CI gate: it reports a staging drift, a missing
``.gitignore`` rule, a local ``fetch`` recipe or obsolete Git-Bash import that
shadows the shared justfile (SR-24/SR-25), and — since the 2026-10-25 structural
audit (SR-01) — a missing or drifted **canonical caller** in
``.github/workflows``.  A reusable
workflow definition (``on: workflow_call``) in the same directory is the callee
itself, not a caller, and is skipped.  Opt-in gate callers are only compared
when the file already exists; their drift is reported as a warning because some
repositories legitimately hand-edit them until the templates expose every
input (``runner`` / ``cargo_args``).

This local gate is deliberately **stricter** than ``celestia-ci-audit``: the
audit downgrades the legacy 273 B / no-permissions / comment-only variants to a
warning so the fleet can migrate incrementally (and so nobody deletes a comment
just to silence the audit), while ``--check`` names any byte difference in the
mandatory trio — its remedy is regeneration, which is exactly what a local
checkout should do.  Use ``ci-audit`` for the fleet backlog and ``init --check``
for "this checkout must be canonical now".

Usage::

    celestia-devtools init             # stage (or refresh if drifted) + gitignore + hooks
    celestia-devtools init --force     # overwrite even if identical
    celestia-devtools init --check     # CI gate: exit 1 if drifted or ungitignored
    celestia-devtools init --no-hooks  # skip automatic commit-msg hook install
    celestia-devtools init --with-workflows  # generate the canonical callers (ref-pinned)
    celestia-devtools init --with-workflows --ref master  # escape hatch: floating @master

Generated callers pin the devtools git ref (default ``@v2026.10``, see
:data:`PINNED_DEVTOOLS_REF`): a bad master commit cannot redefine this
repository's gate semantics until the caller is regenerated onto a newer
anchor ref (a 40-hex SHA or a tag). ``init --check`` and ``fleet-audit`` report ``@master`` (or
stale-pin) callers as **warnings** while the fleet migrates; the upgrade path
is always regeneration, never hand-editing.
"""

from __future__ import annotations
import argparse
import re
import subprocess
from pathlib import Path
import yaml
from celestia_devtools import __version__
from celestia_devtools.core import logger
from importlib.resources import files
import celestia_devtools
from celestia_devtools.vcs.hook import install_hook

DEST_DIR = ".just"
LINK_NAME = "celestia-devtools.just"
INTEROP_NAME = "git-bash-interop.just"
GITIGNORE_RULES = ("/.just/", "/celestia-devtools.just")
_VERSION_RE = re.compile(r"^#\s*Version:\s*(\S+)", re.MULTILINE)

def common_just_path() -> Path:
    """Return the filesystem path to the bundled ``common.just``."""

    try:
        return Path(str(files("celestia_devtools") / "common.just"))
    except Exception:

        return Path(celestia_devtools.__file__).resolve().parent / "common.just"

def _read_version(text: str) -> str | None:
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None

def main() -> int:
    parser = argparse.ArgumentParser(description = "Vendor celestia-devtools justfile recipes into a repo")
    parser.add_argument("--force", action = "store_true", help = "overwrite even if the existing copy is identical")
    parser.add_argument("--check", action = "store_true", help = "report drift without writing (exit 1 if the staged justfile, the " ".gitignore rules, or a canonical caller workflow need updating)")
    parser.add_argument("--name", default = LINK_NAME, help = f"output filename inside {DEST_DIR}/ (default: {LINK_NAME})")
    parser.add_argument("--no-hooks", action = "store_true", help = "skip automatic commit-msg hook install")
    parser.add_argument("--with-workflows", action = "store_true", help = "also generate the three required org workflows " "(commit-msg lint, CI cache policy, PR title check)")
    parser.add_argument("--gate", action = "append", choices = sorted(OPT_IN_GATES), metavar = "NAME", help = "also (re)generate one opt-in gate caller: " + ", ".join(sorted(OPT_IN_GATES)) + " (repeatable; requires --with-workflows)")
    parser.add_argument("--trunk", default = None, metavar = "BRANCH", help = "trigger branch the callers wire to (default: origin/HEAD, else master)")
    parser.add_argument("--ref", default = PINNED_DEVTOOLS_REF, metavar = "REF", help = f"devtools git ref (SHA, tag or branch) the generated callers pin (default: {PINNED_DEVTOOLS_REF}; 'master' is the escape hatch for break-glass consumption of an unmerged fix)")
    args = parser.parse_args()

    if args.trunk is not None:
        try:
            check_trunk(args.trunk)
        except ValueError as exc:
            # Same refusal shape as --ref: a value that cannot be rendered
            # must not reach the file.
            logger.error(f"--trunk: {exc}")
            return 2

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", args.ref or ""):
        logger.error(f"--ref {args.ref!r} is not a valid git ref (letters, digits, '.', '_', '/', '-')")
        return 2

    if re.fullmatch(r"[0-9a-fA-F]+", args.ref or "") and not re.fullmatch(r"[0-9a-fA-F]{40}", args.ref or ""):
        # A short-hex ref is a footgun: the callee clone lanes route only the
        # full 40-hex form to the fetch-the-object lane, so a 7/12-char SHA
        # would hit `git clone --branch` and die with an opaque "Remote branch
        # not found" (R2 F2). Reject it here with the fix in the message.
        logger.error(f"--ref {args.ref} is a short object name; use the full 40-hex SHA (git rev-parse <ref>)")
        return 2

    src = common_just_path()  # 40-hex SHAs are the canonical pin since 2026-10-31; the clone lanes bootstrap them by fetching the exact object.

    if not src.is_file():
        logger.error(f"common.just not found at {src}")
        return 1

    bundled = src.read_text(encoding = "utf-8")
    dest_dir = Path.cwd() / DEST_DIR
    dest = dest_dir / args.name

    # ── --check: CI drift + gitignore gate ───────────────
    if args.check:
        problems = []

        if not dest.is_file():
            problems.append(f"{DEST_DIR}/{args.name} missing — run: celestia-devtools init")
        else:
            current = dest.read_text(encoding = "utf-8")

            if current != bundled:
                cur_ver = _read_version(current)
                problems.append(f"{DEST_DIR}/{args.name} drifted" + (f" (staged v{cur_ver}" if cur_ver else "") + f" ≠ bundled v{__version__}) — run: celestia-devtools init")

        missing_rules = _missing_gitignore_rules()

        if missing_rules:
            problems.append(f".gitignore missing rule(s) {missing_rules} — run: celestia-devtools init")

        problems.extend(_workflow_drift_problems(Path.cwd() / ".github" / "workflows", args.trunk))

        problems.extend(_justfile_shadow_problems(Path.cwd()))

        if problems:
            for p in problems:
                logger.error(p)

            return 1

        logger.ok(f"{DEST_DIR}/{args.name} up to date (v{__version__}) and gitignored")
        return 0

    # ── Stage / refresh ──────────────────────────────────
    dest_dir.mkdir(parents = True, exist_ok = True)

    if dest.is_file():
        current = dest.read_text(encoding = "utf-8")

        if (current == bundled) and not args.force:
            logger.info(f"{DEST_DIR}/{args.name} already up to date (v{__version__})")
        else:
            if not args.force:
                cur_ver = _read_version(current)
                logger.warn(f"{DEST_DIR}/{args.name} is outdated" + (f" (staged v{cur_ver}" if cur_ver else "") + f" ≠ v{__version__}) — updating")

            dest.write_text(bundled, encoding = "utf-8")
    else:
        logger.info(f"staging {DEST_DIR}/{args.name}")
        dest.write_text(bundled, encoding = "utf-8")

    # ── Retire the Git Bash interop file ─────────────────────────────
    # Since the de-bash doctrine (common.just 0.5.0) no recipe in the shared
    # layer uses `[script]` bodies or shebangs, `set script-interpreter` is
    # dead configuration. Remove stale staged copies instead of regenerating.
    interop_path = dest_dir / INTEROP_NAME

    if interop_path.is_file():
        interop_path.unlink()
        logger.ok(f"removed stale {DEST_DIR}/{INTEROP_NAME} — bash is no longer used by any shared recipe")

    if args.force or not _gitignore_has_rules():
        _ensure_gitignore()

    logger.ok(f"staged {DEST_DIR}/{args.name} (v{__version__}) — gitignored, NOT committed. " f"Refresh after upgrading with: celestia-devtools init --force")

    _check_justfile_import(args.name)

    # ── Auto-install commit-msg hook ────────────────────────────────
    if not args.no_hooks:
        hooks_dir = Path.cwd() / ".git" / "hooks"

        if not hooks_dir.is_dir():
            logger.info("not a git repository — skipping hook install")
        else:
            hook_path = hooks_dir / "commit-msg"

            try:
                install_hook(hook_path, devtools_bin = None, force = args.force)
                logger.ok(f"installed commit-msg hook → {hook_path}")
            except SystemExit:
                logger.warn("hook install skipped (use --force to overwrite, --no-hooks to suppress)")

    # ── Opt-in: GitHub Actions commit-lint workflow ───────────────
    if args.with_workflows:
        _ensure_workflows(Path.cwd(), force = args.force, gates = tuple(args.gate or ()), ref = args.ref, trunk = args.trunk)
    elif args.gate:
        logger.error("--gate requires --with-workflows (it extends the generated set)")
        return 2

    return 0

# 规范形态（canonical）：全 org caller **逐字节**相同，改这里等于改全部仓的模板。
# 2026-09-15：此前这里缺 `ready_for_review`，导致 `init --force --with-workflows` 会把
# 已统一的仓退回旧变体，而缺该类型正是 §8.3.6 的死锁形态（draft 转 ready 不触发 lint
# ⇒ 必需 check 不出现 ⇒ 合并被判 BLOCKED）。模板变更必须同步 tests/test_caller_template.py 的钉死用例。
# 2026-09-26（S5-4/W-2 批次 2①）：canonical 采纳车道透传形态（= shittim-chest 已在生产
# 验证的 caller 字节）。此前 canonical 不表达车道 ⇒ hosted 额度失效时想切自托管只能改
# 每个仓的树；现在设 repo 变量 `LINT_RUNNER`/`LINT_LANE` 即可无树切换，且「私仓 hosted
# 绕行 vs 模板合规」的互斥解除。旧 273B 字节保留为 LEGACY（audit 降级 warning，见
# workflow_audit._canonical_caller_findings），存量仓用 `init --with-workflows --force` 渐进迁移。
#: The devtools git ref generated callers pin by default (arch-review
#: 2026-10-26 P2-3; scheme ruling 2026-10-31). A caller referencing
#: ``@master`` lets any single master commit redefine gate semantics for the
#: whole family at once — the python-track verify-versions "ok:true + null
#: baseline" incident ran vacuously on half the fleet exactly this way.
#: **Since 2026-10-31 the canonical pin is a 40-hex SHA** (user ruling over
#: the earlier CalVer-tag scheme): maximally deterministic, standard
#: supply-chain practice, and immune to a moved tag. The anchor advances by
#: regeneration, not by moving anything. The historical ``v<YYYY.MM>`` tags
#: stay in the repo as wave markers and remain legal pins; a SHA anchor must
#: point at a commit that can itself bootstrap SHA refs (the clone lanes
#: fetch-the-exact-object since this change), so the first SHA anchor is the
#: merge commit of the change that introduced that support. Not the package
#: version (0.14.x): the pin freezes *workflow files*, never the Python
#: package, and coupling them would let a lint-tweak release silently
#: re-baseline the fleet. Escape hatch: ``init --with-workflows --ref master``
#: writes the floating form (break-glass consumption of an unmerged fix); the
#: audit reports every ``@master`` caller as a warning while the migration
#: runs.
PINNED_DEVTOOLS_REF = "8bb62f496295a55cf629681641db1e00fafe897b"

#: Rolling baseline tag shape (historical scheme). Used to order a caller's ref against the
#: baseline when both are CalVer tags; anything else (a SHA included) takes
#: the exact-anchor or ``custom`` path in :func:`pin_position`.
_CALVER_RE = re.compile(r"^v(\d{4})\.(\d{2})$")

#: Marker for the callee ref on a template's ``uses:`` line (rendered to
#: ``@<ref>``); never present in a rendered caller.
_REF_MARKER = "@__DEVTOOLS_REF__"

#: Marker line for the ``devtools-ref`` input inside an existing ``with:`` block
#: (rendered to one indented input line when pinned; deleted at ``master``).
_INPUT_MARKER = "__DEVTOOLS_REF_INPUT__\n"

#: Marker line standing in for a whole ``with:`` block that exists only to pass
#: the ref (rendered to ``with:`` + input when pinned; deleted at ``master``).
_WITH_MARKER = "__DEVTOOLS_REF_WITH__\n"

#: Placeholder for the trigger branch in every caller template. It is replaced by
#: :func:`render_caller` with the repository's trunk, so one template serves a
#: ``master``-trunk family and a ``main``-trunk one (celestia-island.github.io).
#: The default render is ``master``, which is byte-identical to the historical
#: templates — the un-migrated fleet must not move when trunk awareness lands.
_TRUNK_MARKER = "__TRUNK__"


def trunk_of(workflows_dir: Path) -> str:
    """The trigger branch of the repository *workflows_dir* belongs to.

    Read from ``refs/remotes/origin/HEAD`` — the same source-of-truth the
    workspace rules use for the trunk — and fall back to ``master`` when the
    remote HEAD is not set (a fresh clone, a worktree without the ref). The
    fallback is the family default, not a guess about the repository.
    """

    repo_root = workflows_dir.parent.parent
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
            capture_output = True, text = True, timeout = 15, check = False,
        )
    except (OSError, subprocess.SubprocessError):
        return "master"

    ref = (out.stdout or "").strip()

    if not ref or out.returncode != 0:
        return "master"

    branch = ref.rsplit("/", 1)[-1]

    return branch or "master"

#: A branch name that is safe inside `branches: [...]` as a bare YAML scalar.
#: The first character is constrained so ``__TRUNK__`` itself is refused.
_TRUNK_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


def check_trunk(trunk: str) -> str:
    """Return *trunk* if it can be rendered as a trigger branch, else raise.

    The trunk lands inside ``branches: [...]`` as a bare scalar. A legal git
    branch name can still carry a YAML flow indicator (``x,y``, ``x]y``,
    ``&x``): rendered bare it either broadens the trigger to several branches
    or writes a file that does not parse — and the drift check, comparing
    against the same bad render, would read it clean. Every render goes
    through :func:`render_caller`, so validating here covers the ``--trunk``
    flag AND the auto-detected ``origin/HEAD``.
    """

    if not _TRUNK_RE.fullmatch(trunk):
        raise ValueError(f"not a renderable branch name (letters, digits, '.', '_', '/'; must start with a letter or digit): {trunk!r}")

    return trunk
def render_caller(template: str, ref: str, trunk: str = "master") -> str:
    """Render a caller *template* against a devtools git *ref*.

    ``master`` renders the historical floating form **byte-for-byte**: no
    ``devtools-ref`` input is passed, so the master render of every template is
    exactly the bytes today's fleet carries — the comparator that classifies
    un-migrated repositories must not move when the pin lands. Any other ref
    (tag or SHA) additionally passes ``devtools-ref: <ref>`` so the callee's
    runtime bootstrap installs the same snapshot the caller pinned — pinning
    the workflow file while the tool floats from master would be cosmetic
    (style-lint.yml set the ``devtools-ref`` input precedent).
    """

    rendered = template.replace(_REF_MARKER, "@" + ref)
    rendered = rendered.replace(_TRUNK_MARKER, check_trunk(trunk))
    # A legacy variant that carries the ref in a ``with: devtools-ref:`` line
    # (instead of the ``_INPUT_MARKER`` line the canonical templates use) is
    # rendered the same way: the bare marker names the same snapshot.
    rendered = rendered.replace("devtools-ref: __DEVTOOLS_REF__", f"devtools-ref: {ref}")
    input_line = f"      devtools-ref: {ref}\n" if ref != "master" else ""
    with_block = f"    with:\n      devtools-ref: {ref}\n" if ref != "master" else ""
    return rendered.replace(_INPUT_MARKER, input_line).replace(_WITH_MARKER, with_block)

#: Caller template source (pre-render). The rendered canonical constant below
#: pins :data:`PINNED_DEVTOOLS_REF`; ``render_caller(_T_COMMIT_LINT, "master")``
#: reproduces the 2026-10-06 canonical bytes exactly, which is what lets the
#: audit classify the un-migrated fleet as "unpinned" instead of "drifted".
_T_COMMIT_LINT = """\
name: Commit Message Lint

# One in-flight run per ref (ci-ops 8.3.3): a superseded dispatch on the same
# ref cancels its predecessor instead of queueing behind it. The old group's
# pull_request half was dead from the 2026-11-06 dispatch-only policy on (L183).
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true

on:
  # Dispatch-only per the 2026-11-06 trigger policy: CI no longer runs on pull
  # requests. Commit-message format is held by review plus the squash subject;
  # this lane stays dispatchable so a PR's commits can still be checked on
  # demand, by number, from any runner.
  workflow_dispatch:
    inputs:
      pr:
        description: "Pull request number to lint"
        required: true
        type: string
permissions:
  # A called workflow cannot grant itself a permission the caller withholds —
  # the mismatch reads as startup_failure. The org default token permissions
  # were tightened on 2026-10-02 and this caller was missed, so the single
  # required check stopped reporting entirely. Grant exactly what the reusable
  # lint declares and nothing more.
  contents: read
  pull-requests: read

jobs:
  lint-commits:
    uses: celestia-island/celestia-devtools/.github/workflows/commit-msg-lint.yml@__DEVTOOLS_REF__
    with:
__DEVTOOLS_REF_INPUT__
      # Lane switch without touching this tree: the org variables resolve to the
      # self-hosted fleet while the hosted lane is down (2026-09-24 account
      # payments: a job sent there sits fifteen minutes with no runner before
      # being cancelled, indistinguishable from "the check never reports").
      runner: ${{ vars.LINT_RUNNER || '["ubuntu-latest"]' }}
      lane: ${{ vars.LINT_LANE || 'hosted' }}
      pr: ${{ inputs.pr }}
"""

#: The canonical caller: the template rendered at the pinned ref. This is what
#: ``init --with-workflows`` writes and what the audits compare against.
WORKFLOW_COMMIT_LINT = render_caller(_T_COMMIT_LINT, PINNED_DEVTOOLS_REF)

#: Pre-L183 form of :data:`_T_COMMIT_LINT` (dead PR halves still in the concurrency
#: and lane expressions). Kept verbatim so callers the fleet has not
#: regenerated yet still classify as generator-owned ``stale`` ("advance by
#: regeneration" warning) instead of ``drifted`` (hand-edit error) — see
#: :data:`LEGACY_TEMPLATE_VARIANTS`.
_T_COMMIT_LINT_PRE_L183 = """\
name: Commit Message Lint

# One in-flight run per pull request (ci-ops 8.3.3): a superseded push cancels
# its predecessor instead of queueing a second lint behind it on the lane the
# repository resolves — which, on the farm, means one slot instead of many.
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: true

on:
  # Dispatch-only per the 2026-11-06 trigger policy: CI no longer runs on pull
  # requests. Commit-message format is held by review plus the squash subject;
  # this lane stays dispatchable so a PR's commits can still be checked on
  # demand, by number, from any runner.
  workflow_dispatch:
    inputs:
      pr:
        description: "Pull request number to lint"
        required: true
        type: string
permissions:
  # A called workflow cannot grant itself a permission the caller withholds —
  # the mismatch reads as startup_failure. The org default token permissions
  # were tightened on 2026-10-02 and this caller was missed, so the single
  # required check stopped reporting entirely. Grant exactly what the reusable
  # lint declares and nothing more.
  contents: read
  pull-requests: read

jobs:
  lint-commits:
    uses: celestia-island/celestia-devtools/.github/workflows/commit-msg-lint.yml@__DEVTOOLS_REF__
    with:
__DEVTOOLS_REF_INPUT__
      # Lane switch without touching this tree: the org variables resolve to the
      # self-hosted fleet while the hosted lane is down (2026-09-24 account
      # payments: a job sent there sits fifteen minutes with no runner before
      # being cancelled, indistinguishable from "the check never reports").
      runner: ${{ vars.LINT_RUNNER || '["ubuntu-latest"]' }}
      lane: ${{ vars.LINT_LANE || 'hosted' }}
      pr: ${{ inputs.pr }}
"""

WORKFLOW_COMMIT_LINT_NO_PERMS = """\
name: Commit Message Lint

on:
  pull_request:
    types: [opened, edited, reopened, ready_for_review, synchronize]
  merge_group:
    types: [checks_requested]
  # Fallback entry for the CNB lane (or an operator): dispatch this workflow on
  # the pull request's head branch, so the single required check is served by
  # the lane that can actually run. See the devtools callee for the lane rules.
  workflow_dispatch:
    inputs:
      pr:
        description: "Pull request number to lint"
        required: true
        type: string

jobs:
  lint-commits:
    uses: celestia-island/celestia-devtools/.github/workflows/commit-msg-lint.yml@master
    with:
      # Lane switch without touching this tree: set the repository variable to
      # '["self-hosted","linux","x64","local"]' to serve the check from the farm
      # (e.g. while the hosted-lane quota for private repos is broken), or clear
      # it to go back to hosted. GitHub requires every check run with this name
      # to succeed, so only one lane reports at a time.
      runner: ${{ vars.LINT_RUNNER || '["ubuntu-latest"]' }}
      lane: ${{ vars.LINT_LANE || 'hosted' }}
      pr: ${{ inputs.pr }}
"""

#: 2026-09-15–2026-09-26 期间的旧 canonical（273 B，sha256 106a93d0…）：仅作审计的
#: 迁移判据——等于它 ⇒ warning（缺车道变量，请再生成）；等于新 canonical ⇒ 干净；
#: 其它 ⇒ error（手改漂移）。新模板落地后**不得**再写这个形态。
WORKFLOW_COMMIT_LINT_LEGACY = """\
name: Commit Message Lint

on:
  pull_request:
    types: [opened, edited, reopened, ready_for_review, synchronize]
  merge_group:
    types: [checks_requested]

jobs:
  lint-commits:
    uses: celestia-island/celestia-devtools/.github/workflows/commit-msg-lint.yml@master
"""

# Canonical caller for the self-hosted cache gate: one line of wiring per repository, so the
# rule cannot be quietly reintroduced by a later workflow edit. What the gate rejects, and
# the measurements behind it, are documented in the callee and in
# `celestia_devtools.ci.cache_policy`.
_T_CI_CACHE = """\
name: CI Cache Policy

on:
  # Basic check (sub-minute, no compile): runs after a squash merge, never on
  # the pull request itself (2026-11-06 trigger policy).
  push:
    branches: [__TRUNK__]
  workflow_dispatch:
jobs:
  cache-policy:
    uses: celestia-island/celestia-devtools/.github/workflows/ci-cache.yml@__DEVTOOLS_REF__
__DEVTOOLS_REF_WITH__
"""

WORKFLOW_CI_CACHE = render_caller(_T_CI_CACHE, PINNED_DEVTOOLS_REF)

# Canonical caller for the org PR-title check. It had no template until 2026-09-20, which is
# why 21 repositories carried a hand-written copy whose `types` omitted `synchronize` -- see
# the constant above for what that omission costs.
_T_PR_TITLE_CHECK = """\
name: PR Title Check

# One in-flight run per ref (ci-ops 8.3.3): a superseded dispatch on the same
# ref cancels its predecessor instead of queueing behind it. The old group's
# pull_request half was dead from the 2026-11-06 dispatch-only policy on (L183).
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true

on:
  # Dispatch-only per the 2026-11-06 trigger policy: CI no longer runs on pull
  # requests. Format is held by review plus the squash subject; the lane stays
  # dispatchable so a patch can still be checked on demand.
  workflow_dispatch:
jobs:
  pr-title-check:
    uses: celestia-island/celestia-devtools/.github/workflows/pr-title-check.yml@__DEVTOOLS_REF__
__DEVTOOLS_REF_WITH__
"""

WORKFLOW_PR_TITLE_CHECK = render_caller(_T_PR_TITLE_CHECK, PINNED_DEVTOOLS_REF)

#: Pre-L183 form of :data:`_T_PR_TITLE_CHECK` (dead PR halves still in the concurrency
#: and lane expressions). Kept verbatim so callers the fleet has not
#: regenerated yet still classify as generator-owned ``stale`` ("advance by
#: regeneration" warning) instead of ``drifted`` (hand-edit error) — see
#: :data:`LEGACY_TEMPLATE_VARIANTS`.
_T_PR_TITLE_CHECK_PRE_L183 = """\
name: PR Title Check

# One in-flight run per pull request (ci-ops 8.3.3): a superseded push cancels
# its predecessor instead of queueing a second title check behind it on the
# lane the repository resolves.
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: true

on:
  # Dispatch-only per the 2026-11-06 trigger policy: CI no longer runs on pull
  # requests. Format is held by review plus the squash subject; the lane stays
  # dispatchable so a patch can still be checked on demand.
  workflow_dispatch:
jobs:
  pr-title-check:
    uses: celestia-island/celestia-devtools/.github/workflows/pr-title-check.yml@__DEVTOOLS_REF__
__DEVTOOLS_REF_WITH__
"""

# Canonical callers for the six gates that had none until 2026-10-24. Until then the
# fleet's other gates existed only as hand-written copies in each repository, which is why
# the same drift kept reappearing: `pr-title-check` lost `synchronize` in five repositories,
# `cnb-overflow` had no lane passthrough anywhere, and `p0-gate` was missing from the one
# repository an open P0 actually covered (evernight). A caller that is generated from one
# template can be audited; a caller that is copied cannot.
#
# `p0-gate` and `family-versions` are opt-in by nature (only a repository named in the P0
# ledger's scope, or one consuming a cross-repository family edge, needs them), so they are
# written by `init --with-workflows` only when asked for explicitly with `--gate`.
#
# `p0-gate` carries NO `devtools-ref` passthrough on purpose: its callee reads the P0
# ledger itself, which is live policy state — a pinned caller would freeze an outdated
# ledger and silently hide open P0s. Pinning the caller still freezes the gate's
# workflow semantics; only the ledger read stays on master by design.
_T_P0_GATE = """\
name: P0 Gate

# An unresolved P0 finding must cost something. This job fails while any P0 whose
# scope covers this repository is still open, unless the pull request explicitly
# acknowledges it with a `P0-ACK: <id>` line in its description.
#
# The ledger lives in celestia-devtools so one place, not seven, decides what is
# still outstanding; the reusable workflow checks out master for exactly that
# reason — a runner-preinstalled copy could read a stale ledger.
#
# `edited` is deliberate: the acknowledgment is written in the PR body, so editing
# the body has to re-run the gate.
#
# The concurrency group MUST differ from the callee's (`p0-gate-${{ github.ref }}`).
# A called workflow's `concurrency` is evaluated in the CALLER's context, so an
# identical group makes the callee cancel the run that invoked it: the caller then
# completes as a failure with zero jobs, which GitHub reports as "workflow file
# issue" — indistinguishable from a broken YAML file. The generated template had
# exactly that collision until 2026-10-24.

on:
  # Dispatch-only per the 2026-11-06 trigger policy: CI no longer runs on pull
  # requests. Format is held by review plus the squash subject; the lane stays
  # dispatchable so a patch can still be checked on demand.
  workflow_dispatch:
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true

jobs:
  p0-gate:
    uses: celestia-island/celestia-devtools/.github/workflows/p0-gate.yml@__DEVTOOLS_REF__
"""

WORKFLOW_P0_GATE = render_caller(_T_P0_GATE, PINNED_DEVTOOLS_REF)

#: Pre-L183 form of :data:`_T_P0_GATE` (dead PR halves still in the concurrency
#: and lane expressions). Kept verbatim so callers the fleet has not
#: regenerated yet still classify as generator-owned ``stale`` ("advance by
#: regeneration" warning) instead of ``drifted`` (hand-edit error) — see
#: :data:`LEGACY_TEMPLATE_VARIANTS`.
_T_P0_GATE_PRE_L183 = """\
name: P0 Gate

# An unresolved P0 finding must cost something. This job fails while any P0 whose
# scope covers this repository is still open, unless the pull request explicitly
# acknowledges it with a `P0-ACK: <id>` line in its description.
#
# The ledger lives in celestia-devtools so one place, not seven, decides what is
# still outstanding; the reusable workflow checks out master for exactly that
# reason — a runner-preinstalled copy could read a stale ledger.
#
# `edited` is deliberate: the acknowledgment is written in the PR body, so editing
# the body has to re-run the gate.
#
# The concurrency group MUST differ from the callee's (`p0-gate-${{ github.ref }}`).
# A called workflow's `concurrency` is evaluated in the CALLER's context, so an
# identical group makes the callee cancel the run that invoked it: the caller then
# completes as a failure with zero jobs, which GitHub reports as "workflow file
# issue" — indistinguishable from a broken YAML file. The generated template had
# exactly that collision until 2026-10-24.

on:
  # Dispatch-only per the 2026-11-06 trigger policy: CI no longer runs on pull
  # requests. Format is held by review plus the squash subject; the lane stays
  # dispatchable so a patch can still be checked on demand.
  workflow_dispatch:
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: true

jobs:
  p0-gate:
    uses: celestia-island/celestia-devtools/.github/workflows/p0-gate.yml@__DEVTOOLS_REF__
"""

_T_FAMILY_VERSIONS = """\
name: Family dependency identity

on:
  # Basic check (sub-minute, no compile): runs after a squash merge, never on
  # the pull request itself (2026-11-06 trigger policy).
  push:
    branches: [__TRUNK__]
  workflow_dispatch:
jobs:
  family-versions:
    uses: celestia-island/celestia-devtools/.github/workflows/family-versions.yml@__DEVTOOLS_REF__
__DEVTOOLS_REF_WITH__
"""

WORKFLOW_FAMILY_VERSIONS = render_caller(_T_FAMILY_VERSIONS, PINNED_DEVTOOLS_REF)

_T_VERIFY_VERSIONS = """\
name: Verify Versions

on:
  # Basic check (sub-minute, no compile): runs after a squash merge, never on
  # the pull request itself (2026-11-06 trigger policy).
  push:
    branches: [__TRUNK__]
  workflow_dispatch:
jobs:
  verify-versions:
    uses: celestia-island/celestia-devtools/.github/workflows/verify-versions.yml@__DEVTOOLS_REF__
__DEVTOOLS_REF_WITH__
"""

WORKFLOW_VERIFY_VERSIONS = render_caller(_T_VERIFY_VERSIONS, PINNED_DEVTOOLS_REF)

_T_RULES_LINT = """\
name: Rules Lint

on:
  # Basic check (sub-minute, no compile): runs after a squash merge, never on
  # the pull request itself (2026-11-06 trigger policy).
  push:
    branches: [__TRUNK__]
  workflow_dispatch:
jobs:
  rules-lint:
    uses: celestia-island/celestia-devtools/.github/workflows/rules-lint.yml@__DEVTOOLS_REF__
__DEVTOOLS_REF_WITH__
"""

WORKFLOW_RULES_LINT = render_caller(_T_RULES_LINT, PINNED_DEVTOOLS_REF)

_T_RELEASE_NOTES = """\
name: Release Notes

on:
  # Release line: tags stay exactly as before; the manual entry is the only
  # addition (2026-11-06 trigger policy — releases are never PR-driven).
  push:
    tags: ["v*"]
  workflow_dispatch:
jobs:
  release-notes:
    permissions:
      contents: write
    uses: celestia-island/celestia-devtools/.github/workflows/release-notes.yml@__DEVTOOLS_REF__
__DEVTOOLS_REF_WITH__
"""

WORKFLOW_RELEASE_NOTES = render_caller(_T_RELEASE_NOTES, PINNED_DEVTOOLS_REF)

#: The CNB spill lane dispatches work to CNB's own runners; the callee never
#: fetches celestia-devtools at runtime, so its caller pins the workflow file
#: only — no ``devtools-ref`` passthrough.
_T_CNB_OVERFLOW = """\
name: CNB Overflow Lane

on:
  # Overflow/mirror sync: runs after a squash merge and on demand, never on the
  # pull request (2026-11-06 trigger policy).
  push:
    branches: [__TRUNK__]
  workflow_dispatch:
    inputs:
      target_sha:
        description: "Commit SHA (empty = branch head)"
        type: string
        default: ""
permissions:
  statuses: write
  actions: read

concurrency:
  group: cnb-overflow-lane-pr-manual
  cancel-in-progress: true

jobs:
  lane:
    uses: celestia-island/celestia-devtools/.github/workflows/cnb-overflow.yml@__DEVTOOLS_REF__
    with:
      target_repo: ${{ github.event.repository.name }}
      target_sha: ${{ inputs.target_sha || github.sha }}
      task: cargo-check
      lane: pr-manual
      queue_threshold: 3
      poll_minutes: 10
    secrets: inherit
"""

WORKFLOW_CNB_OVERFLOW = render_caller(_T_CNB_OVERFLOW, PINNED_DEVTOOLS_REF)

#: Pre-L183 form of :data:`_T_CNB_OVERFLOW` (dead PR halves still in the concurrency
#: and lane expressions). Kept verbatim so callers the fleet has not
#: regenerated yet still classify as generator-owned ``stale`` ("advance by
#: regeneration" warning) instead of ``drifted`` (hand-edit error) — see
#: :data:`LEGACY_TEMPLATE_VARIANTS`.
_T_CNB_OVERFLOW_PRE_L183 = """\
name: CNB Overflow Lane

on:
  # Overflow/mirror sync: runs after a squash merge and on demand, never on the
  # pull request (2026-11-06 trigger policy).
  push:
    branches: [__TRUNK__]
  workflow_dispatch:
    inputs:
      target_sha:
        description: "Commit SHA (empty = branch head)"
        type: string
        default: ""
permissions:
  statuses: write
  actions: read

concurrency:
  group: cnb-overflow-lane-pr-${{ github.event.pull_request.number || 'manual' }}
  cancel-in-progress: true

jobs:
  lane:
    uses: celestia-island/celestia-devtools/.github/workflows/cnb-overflow.yml@__DEVTOOLS_REF__
    with:
      target_repo: ${{ github.event.repository.name }}
      target_sha: ${{ inputs.target_sha || github.event.pull_request.head.sha || github.sha }}
      task: cargo-check
      lane: pr-${{ github.event.pull_request.number || 'manual' }}
      queue_threshold: 3
      poll_minutes: 10
    secrets: inherit
"""

#: Opt-in gate callers: a repository needs only the ones whose scope covers it
#: (P0 ledger scope, a cross-repository family edge, a version line, a repository
#: AGENTS.md, a release tag, or the CNB spill lane), so they are generated only
#: on request. Emitting them all would red repositories that legitimately have
#: no manifests (`family-versions` treats an empty scan as an error) or no tags.
#: Depspec two-form gate caller (2026-12-26). The 36 hand-written callers in the
#: fleet came in two shapes: the full form below (both layers pinned, runner and
#: lane chosen by the org variables, defaulting to the hosted runner) and a
#: bare ``uses:``-only form registered in
#: :data:`LEGACY_TEMPLATE_VARIANTS` as a superseded variant so it classifies as
#: generator-owned ``stale`` rather than hand-edited ``drifted``.
_T_DEPSPEC_LINT = """\
name: Depspec Lint

on:
  push:
    branches:
      - __TRUNK__

jobs:
  depspec:
    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__
    with:
      # Pin both layers (devtools docs/en/ci/workflows.md): the YAML ref above
      # freezes the workflow file, this freezes the CLI the bootstrap installs.
__DEVTOOLS_REF_INPUT__
      # The lane is chosen by the org variables (the same switch
      # commit-msg-lint.yml uses): private repositories are billed per hosted
      # minute, which is why the family routes them to the self-hosted fleet,
      # and where those variables are unset the hosted runner applies.
      runner: ${{ vars.LINT_RUNNER || '["ubuntu-latest"]' }}
      lane: ${{ vars.LINT_LANE || 'hosted' }}
"""

#: The bare caller shape some repos hand-wrote (no ``with:`` block, hosted
#: runner, floating CLI). Registered so the audit reads it as a stale
#: generator rendering instead of a drift.
_T_DEPSPEC_LINT_BARE = """\
name: Depspec Lint

on:
  push:
    branches:
      - __TRUNK__

jobs:
  depspec:
    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__
"""

WORKFLOW_DEPSPEC_LINT = render_caller(_T_DEPSPEC_LINT, PINNED_DEVTOOLS_REF)

#: The advisory variant: a repo whose tree is not yet clean runs the gate in
#: log-only mode (``strict: false``, the callee's own documented switch). It is
#: a product decision per repository, so it is a first-class gate of its own
#: (``--gate depspec-advisory``) and NOT a legacy rendering — regeneration
#: must never flip a repo from advisory to strict.
_T_DEPSPEC_LINT_ADVISORY = _T_DEPSPEC_LINT.replace(
    "      lane: ",
    "      strict: false" + chr(10) + "      lane: ",
    1,
)

WORKFLOW_DEPSPEC_LINT_ADVISORY = render_caller(_T_DEPSPEC_LINT_ADVISORY, PINNED_DEVTOOLS_REF)
_WOWSP_WITH = """
    with:
      runner: ${{ vars.LINT_RUNNER || '["ubuntu-latest"]' }}
      lane: ${{ vars.LINT_LANE || 'hosted' }}
      devtools-ref: __DEVTOOLS_REF__
      strict: false"""

OPT_IN_GATES: dict[str, tuple[str, str, str]] = {"p0": ("p0-gate.yml", WORKFLOW_P0_GATE, "P0 ledger gate"), "family": ("family-versions.yml", WORKFLOW_FAMILY_VERSIONS, "family dependency identity"), "verify": ("verify-versions.yml", WORKFLOW_VERIFY_VERSIONS, "version consistency"), "rules": ("rules-lint.yml", WORKFLOW_RULES_LINT, "rules tree lint"), "release-notes": ("release-notes.yml", WORKFLOW_RELEASE_NOTES, "release notes"), "cnb": ("cnb-overflow-lane.yml", WORKFLOW_CNB_OVERFLOW, "CNB overflow lane"), "depspec": ("depspec-lint.yml", WORKFLOW_DEPSPEC_LINT, "depspec two-form gate"), "depspec-advisory": ("depspec-lint.yml", WORKFLOW_DEPSPEC_LINT_ADVISORY, "depspec two-form gate (advisory)")}

#: caller filename → authored template source (with the render markers). The
#: generator renders these at the requested ``--ref``; the tables above carry
#: the same sources rendered at :data:`PINNED_DEVTOOLS_REF`, so a ref asked for
#: at generation time and a ref compared at audit time can never come from two
#: different texts.
TEMPLATE_SOURCES: dict[str, str] = {"commit-msg-lint.yml": _T_COMMIT_LINT, "ci-cache.yml": _T_CI_CACHE, "pr-title-check.yml": _T_PR_TITLE_CHECK, "p0-gate.yml": _T_P0_GATE, "family-versions.yml": _T_FAMILY_VERSIONS, "verify-versions.yml": _T_VERIFY_VERSIONS, "rules-lint.yml": _T_RULES_LINT, "release-notes.yml": _T_RELEASE_NOTES, "cnb-overflow-lane.yml": _T_CNB_OVERFLOW, "depspec-lint.yml": _T_DEPSPEC_LINT}

#: Gate name → the TEMPLATE it renders (not the shared filename's default). Two
#: gates share ``depspec-lint.yml``; rendering must follow the gate asked for,
#: or ``--gate depspec-advisory`` would write the strict bytes under an
#: advisory label (the 2026-12-26 review catch).
GATE_TEMPLATE_SOURCES: dict[str, str] = {name: TEMPLATE_SOURCES[filename] for name, (filename, _c, _l) in OPT_IN_GATES.items()}
GATE_TEMPLATE_SOURCES["depspec-advisory"] = _T_DEPSPEC_LINT_ADVISORY
#: Every gate that renders to a given caller filename — the audit tries each
#: and keeps the best state, so a sibling gate's file is never mis-reported.
GATES_BY_FILENAME: dict[str, tuple[str, ...]] = {}
for _name, (_filename, _c, _l) in OPT_IN_GATES.items():
    GATES_BY_FILENAME[_filename] = GATES_BY_FILENAME.get(_filename, ()) + (_name,)

#: Superseded renderings of :data:`TEMPLATE_SOURCES` entries, keyed by the
#: CURRENT template string. A fleet file byte-equal to a variant rendered at
#: its own ref classifies as generator-owned ``stale`` ("advance by
#: regeneration" warning), never ``drifted`` (hand-edit error) — the same
#: one-wave-at-a-time migration posture :func:`caller_render_state` already
#: gives ``@master`` callers. First entry: the L183 dead-condition sweep
#: (2026-11-19) pruned dead ``pull_request`` halves from the concurrency and
#: lane expressions; un-regenerated callers carry the pre-sweep bytes.
#: Superseded depspec renderings the fleet carries. Each is a shape some
#: repositories hand-wrote before the caller had a template; a file byte-equal
#: to one of these is generator-owned ``stale`` (regenerate), never ``drifted``.
#:
#: * ``_RLR`` — runner / lane / devtools-ref in that order, no comments (19 repos).
#: * ``_OLDJOB`` — ``name: Depspec-Lint`` and the job keyed ``check`` (the first
#:   hand-written generation, 5 repos).
#: * ``_MAIN`` — the full form on a ``main``-trunk repository; the generator
#:   renders ``master`` (trunk awareness is a separate slice), so until then
#:   this reading keeps github.io out of ``drifted``.
_T_DEPSPEC_LINT_RLR = _T_DEPSPEC_LINT_BARE.replace(
    "    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__",
    "    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__"
    + chr(10) + "    with:"
    + chr(10) + "      runner: ${{ vars.LINT_RUNNER || '[\"ubuntu-latest\"]' }}"
    + chr(10) + "      lane: ${{ vars.LINT_LANE || 'hosted' }}"
    + chr(10) + "      devtools-ref: __DEVTOOLS_REF__",
    1,
)
_T_DEPSPEC_LINT_OLDJOB = _T_DEPSPEC_LINT_BARE.replace("name: Depspec Lint", "name: Depspec-Lint").replace("  depspec:", "  check:")
_T_DEPSPEC_LINT_OLDJOB_LOWER = _T_DEPSPEC_LINT_OLDJOB.replace("name: Depspec-Lint", "name: depspec-Lint")
_T_DEPSPEC_LINT_OLDJOB_REF = _T_DEPSPEC_LINT_OLDJOB.replace("    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__", "    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__" + chr(10) + "    with:" + chr(10) + "      devtools-ref: __DEVTOOLS_REF__", 1)
#: The canonical bytes this template rendered BEFORE its comment was made
#: visibility-neutral (2026-12-27). The first regeneration wave was already in
#: flight with these bytes when the wording changed, so they stay a
#: generator-owned rendering: stale, advance by regenerating.
_T_DEPSPEC_LINT_PRE_VIS = _T_DEPSPEC_LINT.replace(
    '      # The lane is chosen by the org variables (the same switch\n      # commit-msg-lint.yml uses): private repositories are billed per hosted\n      # minute, which is why the family routes them to the self-hosted fleet,\n      # and where those variables are unset the hosted runner applies.',
    '      # This repository is private: a hosted job is billed per minute, so the\n      # lint runs on the self-hosted fleet the org variables name (the same\n      # switch commit-msg-lint.yml uses); the hosted fallback only applies\n      # where the variables are unset.',
    1,
)

_T_DEPSPEC_LINT_ADVISORY_PRE_VIS = _T_DEPSPEC_LINT_ADVISORY.replace(
    '      # The lane is chosen by the org variables (the same switch\n      # commit-msg-lint.yml uses): private repositories are billed per hosted\n      # minute, which is why the family routes them to the self-hosted fleet,\n      # and where those variables are unset the hosted runner applies.',
    '      # This repository is private: a hosted job is billed per minute, so the\n      # lint runs on the self-hosted fleet the org variables name (the same\n      # switch commit-msg-lint.yml uses); the hosted fallback only applies\n      # where the variables are unset.',
    1,
)

_T_DEPSPEC_LINT_MAIN = _T_DEPSPEC_LINT_BARE.replace("      - __TRUNK__", "      - main")
_T_DEPSPEC_LINT_BARE_ADVISORY = _T_DEPSPEC_LINT_BARE.replace("    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__", "    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__" + chr(10) + "    with:" + chr(10) + "      strict: false", 1)


LEGACY_TEMPLATE_VARIANTS: dict[str, tuple[str, ...]] = {
    _T_DEPSPEC_LINT: (
        _T_DEPSPEC_LINT_BARE,
        _T_DEPSPEC_LINT_RLR,
        _T_DEPSPEC_LINT_OLDJOB,
        _T_DEPSPEC_LINT_OLDJOB_LOWER,
        _T_DEPSPEC_LINT_OLDJOB_REF,
        _T_DEPSPEC_LINT_PRE_VIS,
        _T_DEPSPEC_LINT_ADVISORY_PRE_VIS,
        _T_DEPSPEC_LINT_MAIN,
        _T_DEPSPEC_LINT_BARE_ADVISORY,
        _T_DEPSPEC_LINT_BARE.replace(
            "    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__",
            "    uses: celestia-island/celestia-devtools/.github/workflows/depspec-lint.yml@__DEVTOOLS_REF__"
            + _WOWSP_WITH,
            1,
        ),
    ),
    _T_COMMIT_LINT: (_T_COMMIT_LINT_PRE_L183,),
    _T_PR_TITLE_CHECK: (_T_PR_TITLE_CHECK_PRE_L183,),
    _T_P0_GATE: (_T_P0_GATE_PRE_L183,),
    _T_CNB_OVERFLOW: (_T_CNB_OVERFLOW_PRE_L183,)
}
#: The advisory twin of :data:`_T_DEPSPEC_LINT_PRE_VIS`: the advisory render the
#: first wave would have carried before the comment changed. Classified when the
#: advisory gate is the base (``--gate depspec-advisory``).
LEGACY_TEMPLATE_VARIANTS[_T_DEPSPEC_LINT_ADVISORY] = (_T_DEPSPEC_LINT_ADVISORY_PRE_VIS,)

#: The three callers every repository needs, in generation order. Both the
#: generator and ``--check`` read this table, so a new required caller cannot be
#: added in one place and forgotten in the other.
REQUIRED_WORKFLOWS: tuple[tuple[str, str, str], ...] = (("commit-msg-lint.yml", WORKFLOW_COMMIT_LINT, "commit-msg lint"), ("ci-cache.yml", WORKFLOW_CI_CACHE, "CI cache policy"), ("pr-title-check.yml", WORKFLOW_PR_TITLE_CHECK, "PR title check"))

#: The substring every devtools caller line carries. Kept separate so the
#: fail-closed companion below can find lines the extractor cannot read.
_DEVTOOLS_CALLEE_HINT = "celestia-island/celestia-devtools/.github/workflows/"

#: A ``uses:`` line invoking any celestia-devtools reusable workflow, with the
#: ref captured. Deliberately tolerant on the edges: a quoted ref
#: (``uses: "…@master"``) or a trailing comment (``…@master  # break-glass``)
#: used to yield no ref at all, which the pin audit then read as "this
#: repository pins nothing" — a fail-open on exactly the check the pin exists
#: for. ``(?m)^`` still keeps commented-out examples (README snippets pasted
#: into a file header) from counting as consumption.
#: A line whose first token is a ``uses:`` key (optionally a list item, and
#: optionally a quoted key -- ``"uses":`` is the same YAML key).
_USES_KEY_RE = re.compile(r"""(?m)^\s*(?:-\s*)?["']?uses["']?\s*:""")

_DEVTOOLS_USES_RE = re.compile(r"""(?m)^\s*(?:-\s*)?["']?uses["']?\s*:\s*[\"']?celestia-island/celestia-devtools/\.github/workflows/[^\s\"'@]+@([^\s\"'#]+)""")


#: Sibling CANONICAL templates that render to the same caller filename (a
#: per-repository product decision, not a superseded rendering): a file that
#: equals a sibling at its own pinned ref is ``clean`` for this template too,
#: so an advisory repository never reads as drifted or as 'regenerate me'.
#: The sibling gate still renders ITS shape on request; this only affects
#: classification. depspec-lint.yml is the first (strict <-> advisory).
ALT_TEMPLATE_VARIANTS: dict[str, tuple[str, ...]] = {
    _T_DEPSPEC_LINT: (_T_DEPSPEC_LINT_ADVISORY,),
    _T_DEPSPEC_LINT_ADVISORY: (_T_DEPSPEC_LINT,),
}
def devtools_refs_in(text: str) -> list[str]:
    """Refs this workflow file invokes devtools callees at (comments excluded)."""

    return [match.group(1) for match in _DEVTOOLS_USES_RE.finditer(text)]

#: The ``devtools-ref`` input a caller passes inside its ``with:`` block.
_DEVTOOLS_REF_INPUT_RE = re.compile(r"""(?m)^\s+["']?devtools-ref["']?\s*:\s*["']?([^\s\"'#]+)""")

def devtools_ref_inputs_in(text: str) -> list[str]:
    """Values of the ``devtools-ref`` input a workflow passes to the callee.

    The README's commitment is that the pin freezes *both* layers: the ``uses:``
    ref chooses the workflow file, and ``devtools-ref`` chooses the tool the
    callee installs. Pinning only the first is cosmetic.
    """

    return [match.group(1) for match in _DEVTOOLS_REF_INPUT_RE.finditer(text)]

def unparsed_devtools_uses(text: str) -> list[str]:
    """Non-comment lines that name a devtools callee but yield no ref.

    The fail-closed companion to :func:`devtools_refs_in`: a caller line the
    extractor cannot read must surface as such, because the alternative is that
    it reads as "this repository has no devtools callers" — clean.
    """

    leftovers: list[str] = []

    for line in text.splitlines():
        # Only a real key counts: a ``run:`` scalar that merely echoes the hint
        # (a heredoc, a shell script) is text, not a job call — the same
        # distinction `references_callee` makes, and the reason this check must
        # not simply grep for the hint substring.
        if _USES_KEY_RE.match(line) is None:
            continue

        if (_DEVTOOLS_CALLEE_HINT not in line) or (_DEVTOOLS_USES_RE.match(line) is not None):
            continue

        leftovers.append(line.strip())

    return leftovers



def trunk_render(filename: str, trunk: str) -> str:
    """The canonical bytes of caller *filename* rendered for *trunk*.

    ``REQUIRED_WORKFLOWS`` and ``OPT_IN_GATES`` carry templates ALREADY rendered
    at the pinned ref with the default trunk, so re-rendering those with another
    trunk is an identity call — the alias checks would compare a main-trunk
    repository against master bytes and, finding no alias, report the caller as
    missing. The one place the un-rendered source lives is
    :data:`TEMPLATE_SOURCES`; render from it.
    """

    return render_caller(TEMPLATE_SOURCES[filename], PINNED_DEVTOOLS_REF, trunk)

def caller_render_state(text: str, template: str, trunk: str = "master") -> tuple[str, str]:
    """Classify *text* against a caller *template* by the ref it renders at.

    Returns ``(state, ref)`` where state is one of:

    ``clean``
        byte-identical to the template rendered at :data:`PINNED_DEVTOOLS_REF`;
    ``master``
        byte-identical to the template rendered at ``master`` — the historical
        floating form the fleet carries today (migration backlog);
    ``stale``
        byte-identical to the template rendered at some other ref — generator
        output pinned to an earlier baseline (advance by regeneration);
    ``drifted``
        none of the above — hand-edited or from an older generator.

    The un-migrated fleet must land in ``master``, never ``drifted``: a pin
    migration that reddens every repository at once would be reverted, not
    adopted. ``render_caller(t, "master")`` reproducing the pre-pin bytes
    byte-for-byte is what makes that classification possible.
    """

    if text == render_caller(template, PINNED_DEVTOOLS_REF, trunk):
        return "clean", PINNED_DEVTOOLS_REF

    refs = devtools_refs_in(text)

    if len(refs) == 1:
        candidate = refs[0]

        if text == render_caller(template, candidate, trunk):
            return ("master" if candidate == "master" else "stale"), candidate

        # Superseded generator bytes (e.g. pre-L183 dead PR halves): still
        # generator-owned, just one regeneration behind — warn, don't error.
        for sibling in ALT_TEMPLATE_VARIANTS.get(template, ()):
            if text.rstrip() == render_caller(sibling, candidate, trunk).rstrip():
                # A sibling canonical shape (strict vs advisory) is this repo's
                # own choice, so it is judged exactly like the primary shape: in
                # place only at the current pin; a floating or older ref is still
                # reported, or the next pin bump would advance this file silently.
                if candidate == PINNED_DEVTOOLS_REF:
                    return "clean", candidate
                return ("master" if candidate == "master" else "stale"), candidate
        for legacy in LEGACY_TEMPLATE_VARIANTS.get(template, ()):
            # Trailing blank lines are not a hand edit: three fleet files differ
            # from their shape only by EOF whitespace.
            if text.rstrip() == render_caller(legacy, candidate, trunk).rstrip():
                return "stale", candidate

    return "drifted", (refs[0] if refs else "?")

def pin_position(ref: str) -> str:
    """Where *ref* sits relative to :data:`PINNED_DEVTOOLS_REF`.

    ``baseline`` | ``older`` | ``newer`` | ``custom``. Only ``older`` may be told
    to regenerate at the baseline: a repository that already advanced to a newer
    CalVer tag would be *downgraded* by that advice, and regenerating is exactly
    what the printed command does.

    Exact-anchor equality is checked first so a SHA anchor (the canonical pin
    since 2026-10-31) reads as ``baseline``; two DIFFERENT SHAs cannot be
    ordered without git history, so a non-anchor SHA stays ``custom`` (its
    warning says regenerate-to-advance, never downgrade).
    """

    if (ref or "") == PINNED_DEVTOOLS_REF:
        return "baseline"

    baseline = _CALVER_RE.match(PINNED_DEVTOOLS_REF)
    match = _CALVER_RE.match(ref or "")

    if (baseline is None) or (match is None):
        return "custom"

    if match.group(0) == baseline.group(0):
        return "baseline"

    ahead = (int(match.group(1)), int(match.group(2))) > (int(baseline.group(1)), int(baseline.group(2)))
    return "newer" if ahead else "older"

def _pin_warning(rel: str, state: str, ref: str, regenerate: str) -> str:
    """The warning line for a caller that is not at the current pin."""

    if state == "master":
        return f"{rel} pins nothing: it invokes the devtools callee at @master, so any master commit instantly redefines this gate's semantics (P2-3) — regenerate with: {regenerate}"

    position = pin_position(ref)

    if position == "newer":
        return f"{rel} is pinned to @{ref}, which is AHEAD of the baseline @{PINNED_DEVTOOLS_REF} — advance PINNED_DEVTOOLS_REF, do not regenerate this caller downwards"

    if position == "custom":
        if re.fullmatch(r"[0-9a-fA-F]{40}", ref or ""):
            return f"{rel} is pinned to SHA @{ref[:12]}…, which is not the current anchor @{PINNED_DEVTOOLS_REF} — the audit does not order a SHA against other anchor kinds; regenerate with: {regenerate} to advance to the anchor"

        return f"{rel} is pinned to @{ref}, which is not the current baseline kind (a tag or a commit is legal) — the audit cannot order it against @{PINNED_DEVTOOLS_REF}"

    return f"{rel} is pinned to @{ref} (current pin @{PINNED_DEVTOOLS_REF}) — regenerate with: {regenerate} to advance"

#: The gate a stale caller should regenerate with: the file mode wins.
#: A caller carrying ``strict: false`` is an advisory repository; hinting the
#: strict gate would write the strict bytes and let the carry-over re-append
#: ``strict: false`` after ``lane:`` — a shape that classifies as drifted
#: forever (the 2026-12-26 review catch). Any sibling gate whose rendered
#: template carries the same mode is the one that converges.
def _hint_gate(names: tuple[str, ...], text: str) -> str:
    advisory = "strict: false" in text
    for name in names:
        rendered = GATE_TEMPLATE_SOURCES[name]
        if ("strict: false" in rendered) == advisory:
            return name
    return names[0]

def unpinned_caller_warnings(workflows_dir: Path, trunk: str | None = None) -> list[str]:
    """Callers of devtools reusable workflows not at the current pin.

    Scans every workflow file (not just the table filenames) so hand-written
    callers — style-lint adoption, gates without templates yet — are reported
    too; callee definitions are skipped. ``@master`` is a warning, not an
    error, for as long as the fleet migration runs (P2-3).
    """

    warnings: list[str] = []
    trunk = trunk or trunk_of(workflows_dir)
    if trunk_problem(trunk) is not None:
        return []  # the drift channel reports the repository
    table: dict[str, tuple[str, str, str]] = {}

    for filename, _rendered, _label in REQUIRED_WORKFLOWS:
        table[filename] = (TEMPLATE_SOURCES[filename], "celestia-devtools init --with-workflows --force", ())

    for filename, names in GATES_BY_FILENAME.items():
        # The first gate registered for a filename is its primary (depspec, not
        # depspec-advisory): the hint names it, and the state is the best across
        # every gate that owns the file (see opt_in_drift_warnings).
        primary = names[0]
        table[filename] = (GATE_TEMPLATE_SOURCES[primary], f"celestia-devtools init --with-workflows --gate {primary} --force", names)

    if not workflows_dir.is_dir():
        return warnings

    for path in sorted(workflows_dir.glob("*.y*ml")):
        try:
            text = path.read_bytes().decode("utf-8", errors = "replace")
        except OSError:
            continue

        if _is_callee_definition(text):
            continue

        entry = table.get(path.name)

        if entry is not None:
            _RANK = {"clean": 0, "master": 1, "stale": 2, "drifted": 3}
            if entry[2]:
                state, ref = min(
                    (caller_render_state(text, GATE_TEMPLATE_SOURCES[n], trunk) for n in entry[2]),
                    key=lambda t: _RANK[t[0]],
                )
            else:
                state, ref = caller_render_state(text, entry[0], trunk)
            rel = f".github/workflows/{path.name}"

            if state in ("master", "stale"):
                hint_gate = _hint_gate(entry[2], text) if entry[2] else None
                hint = (
                    f"celestia-devtools init --with-workflows --gate {hint_gate} --force"
                    if hint_gate
                    else entry[1]
                )
                warnings.append(_pin_warning(rel, state, ref, hint))

            continue

        # Not a template-owned file: warn per floating ref only (a tag or SHA
        # reference is a pin by definition; only @master floats).
        refs = devtools_refs_in(text)

        if "master" in refs:
            rel = f".github/workflows/{path.name}"
            warnings.append(_pin_warning(rel, "master", "master", "regenerate the caller with a pinned devtools ref"))

    return warnings

def _is_callee_definition(text: str) -> bool:
    """True for the reusable workflow itself (``on: workflow_call``).

    ``celestia-devtools`` hosts all nine callees in its own
    ``.github/workflows``; comparing those against the caller templates would
    flag the control plane as drifted from itself.

    The trigger is read from the parsed document, not from a substring: a
    caller whose comment merely mentions ``workflow_call:`` must still be
    compared (a substring test would silently exempt any drifted file that
    quotes the word — a one-line bypass of this gate).
    """

    try:
        root = yaml.compose(text, Loader = yaml.SafeLoader)
    except yaml.YAMLError:
        # Unparseable: not a callee. The caller comparison then reports drift,
        # which is the honest outcome for a file GitHub cannot run either.
        return False

    if not isinstance(root, yaml.nodes.MappingNode):
        return False

    for key, value in root.value:
        if not isinstance(key, yaml.nodes.ScalarNode) or (key.value != "on"):
            continue

        if isinstance(value, yaml.nodes.ScalarNode):
            return value.value == "workflow_call"

        if isinstance(value, yaml.nodes.SequenceNode):
            return any(isinstance(item, yaml.nodes.ScalarNode) and (item.value == "workflow_call") for item in value.value)

        if isinstance(value, yaml.nodes.MappingNode):
            return any(isinstance(item_key, yaml.nodes.ScalarNode) and (item_key.value == "workflow_call") for item_key, _item_value in value.value)

    return False

def _canonical_alias(workflows_dir: Path, template: str, filename: str) -> Path | None:
    """A differently-named file carrying the canonical caller bytes.

    Eight repositories landed the byte-identical CI-cache caller as
    ``cache-policy.yml`` before the template named it ``ci-cache.yml``.
    Regenerating the canonical name would install a second caller for the same
    check, so content identity counts as "in place" and the caller is asked to
    rename it instead.
    """

    for candidate in sorted(workflows_dir.glob("*.y*ml")):
        if candidate.name == filename:
            continue

        try:
            if candidate.read_bytes().decode("utf-8", errors = "replace") == template:
                return candidate
        except OSError:
            continue

    return None



def trunk_problem(trunk: str) -> str | None:
    """Why *trunk* cannot be rendered as a trigger branch, or ``None``.

    :func:`render_caller` refuses an unrenderable trunk by raising, which is
    right for a write. A read (``init --check`` or a workspace fleet audit)
    must not crash on such a repository: it reports the repository instead,
    so one odd ``origin/HEAD`` cannot take the whole audit down with it.
    """

    try:
        check_trunk(trunk)
    except ValueError as exc:
        return f"trigger branch from origin/HEAD is {exc} — fix the branch name (or pass --trunk) before generating or auditing callers"

    return None

def workflow_drift_problems(workflows_dir: Path, trunk: str | None = None) -> list[str]:
    """Missing/drifted mandatory callers under *workflows_dir* (pure).

    A caller rendered at ``@master`` (the fleet's current stock) or at a stale
    pin is **not** a problem here: it is generator-owned bytes whose only issue
    is which ref it pins, and that migration reports as a warning
    (:func:`unpinned_caller_warnings`) so the fleet re-pins wave by wave instead
    of going red all at once.
    """
    problems: list[str] = []
    trunk = trunk or trunk_of(workflows_dir)

    unrenderable = trunk_problem(trunk)

    if unrenderable is not None:
        return [f".github/workflows: {unrenderable}"]

    for filename, _rendered, _label in REQUIRED_WORKFLOWS:
        path = workflows_dir / filename
        rel = f".github/workflows/{filename}"

        if not path.is_file():
            alias = _canonical_alias(workflows_dir, trunk_render(filename, trunk), filename)

            if alias is not None:
                continue

            problems.append(f"{rel} missing — run: celestia-devtools init --with-workflows")
            continue

        text = path.read_bytes().decode("utf-8", errors = "replace")

        if _is_callee_definition(text):
            continue

        state, _ref = caller_render_state(text, TEMPLATE_SOURCES[filename], trunk)

        if state == "drifted":
            canonical = trunk_render(filename, trunk)
            problems.append(f"{rel} drifted ({len(text.encode('utf-8'))} B ≠ canonical {len(canonical.encode('utf-8'))} B) — run: celestia-devtools init --with-workflows --force")

    return problems

def alias_warnings(workflows_dir: Path, trunk: str | None = None) -> list[str]:
    """Mandatory callers that exist under a different (canonical-bytes) name."""
    warnings: list[str] = []
    trunk = trunk or trunk_of(workflows_dir)
    if trunk_problem(trunk) is not None:
        return []  # the drift channel reports the repository

    for filename, _rendered, _label in REQUIRED_WORKFLOWS:
        if (workflows_dir / filename).is_file():
            continue

        alias = _canonical_alias(workflows_dir, trunk_render(filename, trunk), filename)

        if alias is not None:
            warnings.append(f".github/workflows/{filename} present only as {alias.name} — rename it to {filename} (regenerating would install a second caller)")

    return warnings

def opt_in_drift_warnings(workflows_dir: Path, trunk: str | None = None) -> list[str]:
    """Drifted opt-in callers (warnings, not failures — inputs are hand-edited).

    Unpinned (``@master``) and stale-pin forms are generator-owned bytes; they
    get the dedicated pin warning instead of the drift one.
    """
    warnings: list[str] = []
    trunk = trunk or trunk_of(workflows_dir)
    if trunk_problem(trunk) is not None:
        return []  # the drift channel reports the repository

    _RANK = {"clean": 0, "master": 1, "stale": 2, "drifted": 3}
    for filename, names in GATES_BY_FILENAME.items():
        path = workflows_dir / filename
        rel = f".github/workflows/{filename}"

        if not path.is_file():
            continue

        text = path.read_bytes().decode("utf-8", errors = "replace")

        if _is_callee_definition(text):
            continue

        # Try every gate that owns this filename and keep the best verdict, so a
        # sibling gate's canonical file (advisory) is never mis-reported as stale
        # under the other gate's name.
        best = min(
            (caller_render_state(text, GATE_TEMPLATE_SOURCES[n], trunk) + (n,) for n in names),
            key=lambda t: (_RANK[t[0]], t[2]),
        )
        state, ref, _best = best
        name = _hint_gate(names, text)
        label = OPT_IN_GATES[name][2]

        if state in ("master", "stale"):
            warnings.append(_pin_warning(rel, state, ref, f"celestia-devtools init --with-workflows --gate {name} --force"))
            continue

        if state == "drifted":
            warnings.append(f"{rel} drifted from the {label} template — regenerate with: celestia-devtools init --with-workflows --gate {name} --force (hand-edited inputs are why this is a warning, not a failure)")

    return warnings

def _workflow_drift_problems(workflows_dir: Path, trunk: str | None = None) -> list[str]:
    """``init --check`` view: mandatory problems plus logged pin/drift warnings."""
    problems = workflow_drift_problems(workflows_dir, trunk)

    for warning in alias_warnings(workflows_dir, trunk) + opt_in_drift_warnings(workflows_dir, trunk) + unpinned_caller_warnings(workflows_dir, trunk):
        logger.warn(warning)

    return problems

def _justfile_shadow_problems(repo_root: Path) -> list[str]:
    """Local copies of the shared recipes that shadow the staged justfile.

    ``common.just`` provides ``fetch`` and imports are optional, so a repository
    that also defines its own ``fetch`` silently overrides the shared one (the
    fleet audit found 37 such copies — 28 still on the retired ``dev`` fallback
    URL and 9 on ``master`` (SR-24)). The Git-Bash interop import is obsolete
    since bash was banned in recipes (SR-25); ``init`` warns about it,
    ``--check`` fails.
    """
    justfile = repo_root / "justfile"

    if not justfile.is_file():
        return []

    text = justfile.read_text(encoding = "utf-8", errors = "replace")
    problems: list[str] = []

    # `fetch := "…"` is a variable assignment, not the recipe; and an indented
    # `fetch:` is a recipe-body line. The fleet has both real `fetch URL='':`
    # recipes and `fetch-icons:`-style prefixes, so the lookaheads are load-bearing.
    if re.search(r"(?m)^fetch(?!\s*:=)(?=\s|:)", text):
        problems.append("justfile defines a local `fetch` recipe — delete it; the shared common.just provides fetch (a local copy shadows it and its fallback URL drifts)")

    if re.search(r"(?m)^\s*import\??\s+[\"'][^\"']*git-bash-interop\.just[\"']", text):
        problems.append("justfile imports the obsolete .just/git-bash-interop.just — delete the import line (bash is banned in shared recipes)")

    return problems

#: A key under a caller's top-level job `with:` block (6-space indent). MULTILINE:
#: the block is located line by line over the whole file, so `^` must anchor
#: at every line, not only the first (without it findall saw nothing and every
#: key read as repo-specific, duplicating the template's).
_WITH_KEY_RE = re.compile(r"^      ([A-Za-z_][A-Za-z0-9_-]*):(.*)$", re.MULTILINE)

def _carry_over_inputs(existing: str, rendered: str) -> str:
    """Re-append the `with:` inputs an existing caller carries beyond the template's.

    A caller's `with:` block mixes two kinds of keys. The template's own are
    rendered from :data:`TEMPLATE_SOURCES` and follow the template. The rest
    are THIS repository's opt-in choices -- 0721's `runner:` on verify-versions
    and family-versions (#20: the hosted lane, so the trunk check cannot sit
    unseen on a busy farm), the only repo-specific inputs in the fleet. Those
    lived only in the file, so `--force` erased them on every regeneration (the
    2026-12-12 anchor wave did exactly that; 0721 was restored by hand).

    Carries only what it can prove safe; every other shape returns *rendered*
    untouched rather than guess:

    - exactly one `with:` block in the existing caller, at the job's top level
      (4-space `with:`, 6-space keys). Two jobs each with a block would have
      nowhere correct to land in a one-job template;
    - the rendered side has a `with:` block too. The ``master`` render has
      none: carrying into it would raise mid-loop and leave later callers
      unregenerated;
    - every entry in the block is single-line `key: value`. A folded scalar
      (`>-`), a nested map or any continuation line means the WHOLE block is
      left alone -- a key head carried without its value parses as an empty
      string, silently;
    - a comment line directly above a carried key travels with it. The comment
      is usually the reason the input exists, which is why this is a line walk
      and not a YAML round-trip.

    A key the template renders is never carried: the template wins, or an old
    `devtools-ref` would ride along -- the exact bug the pin exists to prevent.
    """

    if (existing.count("    with:") != 1) or ("    with:" not in rendered):
        return rendered

    # U+FFFD means the caller was not valid UTF-8 and bytes were replaced on
    # read. Writing a replaced byte back into a value would corrupt it; the
    # parent simply overwrote such a file, so leave it to the template.
    if "\ufffd" in existing:
        return rendered

    # `devtools-ref` belongs to the template under every ref. The ``master``
    # render omits it (the floating form), so it is not in `rendered_keys` --
    # without this an existing pinned caller's stale ref would ride along into
    # the escape-hatch render and read as `drifted`.
    rendered_keys = {m.group(1) for m in _WITH_KEY_RE.finditer(rendered)} | {"devtools-ref"}
    block = []
    in_with = False

    for line in existing.splitlines():
        if line == "    with:":
            in_with = True
            continue

        if not in_with:
            continue

        if line.startswith("        "):
            # a continuation of the previous entry's value: that entry is not
            # single-line, and a key head carried without its value would parse
            # as an empty string. Leave the whole block alone.
            return rendered

        if line.startswith("      "):
            block.append(line)
            continue

        if not line.strip():
            continue

        break

    carried = []
    queued = []

    for line in block:
        # comment lines (any form) queue up and travel with the next key
        if line.lstrip().startswith("#"):
            queued.append(line)
            continue

        m = _WITH_KEY_RE.match(line)

        if not m:
            return rendered

        if m.group(1) in rendered_keys:
            queued = []
            continue

        if m.group(2).strip() in ("", "|", "|-", ">", ">-"):
            return rendered

        carried.extend(queued)
        queued = []
        carried.append(line)

    if not carried:
        return rendered

    out = rendered.rstrip("\n").splitlines()
    last = max(i for i, ln in enumerate(out) if _WITH_KEY_RE.match(ln))
    out[last + 1 : last + 1] = carried
    return "\n".join(out) + "\n"

def _ensure_workflows(repo_root: Path, *, force: bool = False, gates: tuple[str, ...] = (), ref: str = PINNED_DEVTOOLS_REF, trunk: str | None = None) -> None:
    trunk = trunk or trunk_of(repo_root / ".github" / "workflows")
    # Fail before the first file is written: an unrenderable trunk (a legal
    # git branch carrying a YAML flow indicator) must not leave half a caller
    # set behind. render_caller refuses it per render; this refuses it up front.
    check_trunk(trunk)

    workflows_dir = repo_root / ".github" / "workflows"
    workflows_dir.mkdir(parents = True, exist_ok = True)

    wanted = [(filename, _canonical, label, None) for filename, _canonical, label in REQUIRED_WORKFLOWS]

    for gate in gates:
        filename, _canonical, label = OPT_IN_GATES[gate]
        wanted.append((filename, _canonical, label, gate))

    for filename, _canonical, label, gate in wanted:
        target = workflows_dir / filename
        source = GATE_TEMPLATE_SOURCES[gate] if gate is not None else TEMPLATE_SOURCES[filename]
        template = render_caller(source, ref, trunk)

        if target.exists() and not force:
            logger.info(f"{filename} already exists — skipping (use --force to regenerate)")
            continue

        if not target.exists():
            alias = _canonical_alias(workflows_dir, template, filename)

            if alias is not None:
                logger.warn(f"{filename} not generated: {alias.name} already carries the " f"canonical caller — rename it to {filename} instead " "(generating would install a second caller for the same check)")
                continue

        # A regenerated caller keeps the `with:` inputs this repository
        # added beyond the template's (see _carry_over_inputs); a fresh one
        # has nothing to carry.
        if target.exists():
            # errors="replace": a caller that is not valid UTF-8 must not abort
            # the regeneration (the parent simply overwrote it). _carry_over_inputs
            # sees the U+FFFD and leaves the file to the template.
            template = _carry_over_inputs(target.read_text(encoding = "utf-8", errors = "replace"), template)

        # write_bytes, not write_text: the generated callers are pinned
        # byte-for-byte across the fleet, and write_text's default
        # newline=os.linesep would turn their LF into CRLF on Windows.
        target.write_bytes(template.encode("utf-8"))
        logger.ok(f"generated {label} workflow → {target} (devtools ref @{ref})")

def _check_justfile_import(name: str) -> None:
    """Print a hint if the repo's justfile doesn't import the staged file."""
    justfile = Path.cwd() / "justfile"
    recipe_import = f'import? "./{DEST_DIR}/{name}"'
    interop_import = f'import? "./{DEST_DIR}/{INTEROP_NAME}"'

    if not justfile.is_file():
        logger.info("no justfile found — create one starting with:")
        print(f"\n    {recipe_import}\n")
        return

    content = justfile.read_text(errors = "replace")
    has_recipes = (recipe_import in content) or (f'import "./{DEST_DIR}/{name}"' in content)

    if interop_import in content:
        logger.warn(f"justfile still imports {DEST_DIR}/{INTEROP_NAME} — that file is " f"obsolete (bash is banned in recipes); delete the import line")

    if has_recipes:
        logger.info(f"justfile already imports {DEST_DIR}/{name}")
    else:
        logger.info("add near the top of your justfile:")
        print(f"\n    {recipe_import}\n")

def _gitignore_path() -> Path:
    return Path.cwd() / ".gitignore"

def _gitignore_has_rules() -> bool:
    """True if .gitignore already contains all required ignore rules."""
    return not _missing_gitignore_rules()

def _missing_gitignore_rules() -> list[str]:
    """Return the subset of GITIGNORE_RULES not yet present in .gitignore."""
    gi = _gitignore_path()

    if not gi.is_file():
        return list(GITIGNORE_RULES)

    lines = gi.read_text(encoding = "utf-8", errors = "replace").splitlines()
    stripped = {ln.strip() for ln in lines}
    return [r for r in GITIGNORE_RULES if r not in stripped]

def _ensure_gitignore() -> None:
    """Append any missing GITIGNORE_RULES to .gitignore (idempotent)."""
    missing = _missing_gitignore_rules()

    if not missing:
        return

    gi = _gitignore_path()
    header = "\n# celestia-devtools: staged-on-demand shared justfile recipes " "(celestia-devtools init / just fetch)\n"

    with gi.open("a", encoding = "utf-8") as f:
        if (gi.stat().st_size > 0) and not gi.read_text(encoding = "utf-8").endswith("\n"):
            f.write("\n")

        f.write(header)

        for rule in missing:
            f.write(f"{rule}\n")

    logger.ok(f"added .gitignore rule(s): {', '.join(missing)}")

if __name__ == "__main__":
    raise SystemExit(main())
