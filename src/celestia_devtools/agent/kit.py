#!/usr/bin/env python3
"""Agent confidence kit: brief, packet, doctor, handoff, confidence, prompt, fleet.

The kit is runtime-neutral.  DSH can paste ``agent prompt`` into a subagent
brief; entelecheia can consume the same YAML/JSON contracts from its prompt
and reflection layers.  The CLI is the shared implementation, not a
DSH-specific wrapper.

Subcommands::

    brief       Print the one-page context an agent needs before editing
    doctor      Pre-flight the repo/worktree and print READY/DEGRADED/BLOCKED
    packet      Create, validate or schema a task packet
    handoff     Produce a handoff block from the current git state
    confidence  Validate a confidence block (high/medium/low + evidence)
    prompt      Render the lead/implementer/reviewer prompt for a packet
    fleet       Read-only readiness table over every sibling repo
"""

from __future__ import annotations
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
import yaml
from celestia_devtools.agent import contracts

FAMILY_NAMES = ("kirino", "plana", "hikari", "akivili", "lacrymira", "hare", "himari", "noa", "evernight", "entelecheia")
JUST_RESERVED = {"set", "import", "export", "alias", "mod", "include"}
TRUNK_NAMES = {"master", "main"}

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output = True, text = True, check = False)
    except OSError as exc:
        return subprocess.CompletedProcess(args = ["git", "-C", str(repo), *args], returncode = 127, stdout = "", stderr = str(exc))

def _git_text(repo: Path, *args: str) -> str:
    proc = _git(repo, *args)

    if proc.returncode != 0:
        return ""

    return proc.stdout.strip()

def _read_text(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding = "utf-8", errors = "replace")[:limit]
    except OSError:
        return ""

def _first_heading(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()

        if stripped.startswith("# "):
            return stripped[2:].strip()

        match = re.search(r"<h1[^>]*>(.*?)</h1>", stripped, re.IGNORECASE)

        if match:
            return re.sub(r"<[^>]+>", "", match.group(1)).strip()

    return ""

def _first_paragraph(text: str) -> str:
    lines = []

    for raw in text.splitlines():
        line = raw.strip()

        if not line or line.startswith(("#", "<", "!", "[!", ">", "|", "```")):
            if lines:
                break

            continue

        # Language selectors and badge rows are navigation, not a summary.
        if re.match(r"^\*\*.+\*\*\s*·?$", line) or re.match(r"^\[[^\]]+\]\(\./docs/[^)]+README\.md\)\s*·?$", line):
            continue

        if (" · " in line) and ("](" in line):
            continue

        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"[*_`]", "", line)
        lines.append(line)

        if sum(len(item) for item in lines) > 280:
            break

    return " ".join(lines)[:280]

def _html_summary(text: str) -> str:
    match = re.search(r"<p[^>]*>\s*(?:<strong>)?(.*?)(?:</strong>)?\s*</p>", text, re.IGNORECASE | re.DOTALL)

    if not match:
        return ""

    body = re.sub(r"<[^>]+>", "", match.group(1)).strip()

    if not body or body.startswith("!"):
        return ""

    return " ".join(body.split())[:280]

def _readme(repo: Path) -> tuple[str, str]:
    for name in ("README.md", "README.rst", "README"):
        path = repo / name

        if path.exists():
            text = _read_text(path)
            summary = _first_paragraph(text)

            if not summary:
                summary = _html_summary(text)

            return _first_heading(text), summary

    return "", ""

def _just_recipes(repo: Path) -> list[str]:
    path = repo / "justfile"

    if not path.exists():
        path = repo / "Justfile"

    if not path.exists():
        return []

    recipes = []

    for line in _read_text(path, 2000000).splitlines():
        if not line or line.lstrip().startswith("#"):
            continue

        if line[0].isspace() and not line.startswith("\t"):
            continue

        stripped = line.lstrip("\t")
        match = re.match(r"^([A-Za-z0-9_-]+)(?:\s+[^:]*)?:", stripped)

        if not match:
            continue

        name = match.group(1)

        if (name not in JUST_RESERVED) and (name not in recipes):
            recipes.append(name)

    return recipes

def _package_json(repo: Path) -> dict:
    path = repo / "package.json"

    if not path.exists():
        return {}

    try:
        return json.loads(_read_text(path, 100000))
    except json.JSONDecodeError:
        return {}

def _cargo_package(repo: Path) -> dict:
    path = repo / "Cargo.toml"

    if not path.exists():
        return {}

    text = _read_text(path, 100000)
    name = re.search(r'(?m)^\s*name\s*=\s*"([^"]+)"', text)

    return {"name": name.group(1) if name else repo.name, "text": text}

def _detect_verify(repo: Path, recipes: list[str], package: dict) -> list[str]:
    if "gate" in recipes:
        return ["just gate"]

    if "verify" in recipes:
        return ["just verify"]

    if "test" in recipes:
        return ["just test"]

    scripts = package.get("scripts") or {}

    if isinstance(scripts, dict):
        runner = "pnpm" if (repo / "pnpm-lock.yaml").exists() else "npm"

        if "verify" in scripts:
            return [f"{runner} run verify"]

        if "test" in scripts:
            return [f"{runner} test"]

    if (repo / "Cargo.toml").exists():
        return ["cargo test"]

    if (repo / "pyproject.toml").exists():
        return ["python -m pytest"]

    return []

def _detect_build(repo: Path, recipes: list[str], package: dict) -> list[str]:
    if "build" in recipes:
        return ["just build"]

    scripts = package.get("scripts") or {}

    if isinstance(scripts, dict) and ("build" in scripts):
        runner = "pnpm" if (repo / "pnpm-lock.yaml").exists() else "npm"

        return [f"{runner} run build"]

    if (repo / "Cargo.toml").exists():
        return ["cargo build"]

    return []

def _family_deps(repo: Path, package: dict, cargo_text: str) -> list[str]:
    deps = set()

    for name in FAMILY_NAMES:
        if re.search(rf"(?m)^\s*{re.escape(name)}\s*[.=]", cargo_text):
            deps.add(name)

    for section in ("dependencies", "devDependencies", "peerDependencies"):
        block = package.get(section) or {}

        if not isinstance(block, dict):
            continue

        for key in block:
            if key.startswith("@celestia-island/"):
                deps.add(key.rsplit("/", 1)[-1])

    return sorted(deps)

def collect_facts(repo: Path) -> dict:
    repo = repo.resolve()
    probe = _git(repo, "rev-parse", "--git-dir")
    is_git = probe.returncode == 0
    git_error = ""

    if not is_git and (repo / ".git").exists():
        git_error = probe.stderr.strip() or "git probe failed"

    facts = {"path": str(repo), "name": repo.name, "repo_name": repo.name, "is_git": is_git, "git_error": git_error, "origin": "", "branch": "", "head": "", "head_date": "", "dirty": False, "dirty_count": 0, "worktree": (repo / ".git").is_file(), "agents": (repo / "AGENTS.md").exists(), "justfile": (repo / "justfile").exists() or (repo / "Justfile").exists(), "caches": {"node_modules": (repo / "node_modules").exists(), "target": (repo / "target").exists()}, "readme_title": "", "readme_summary": "", "description": "", "recipes": [], "verify": [], "build": [], "family_deps": [], "manifests": [], "recent": []}

    if not is_git:
        return facts

    facts["origin"] = _git_text(repo, "remote", "get-url", "origin")
    common_dir = _git_text(repo, "rev-parse", "--git-common-dir")

    if common_dir:
        common = Path(common_dir)

        if not common.is_absolute():
            common = repo / common

        facts["repo_name"] = common.resolve().parent.name

    facts["branch"] = _git_text(repo, "rev-parse", "--abbrev-ref", "HEAD")
    facts["head"] = _git_text(repo, "rev-parse", "--short", "HEAD")

    if facts["branch"] == "HEAD":
        facts["branch"] = f"detached@{facts['head']}"

    if not facts["branch"]:
        facts["branch"] = "(unborn)"

    facts["head_date"] = _git_text(repo, "log", "-1", "--format=%ad", "--date=short")
    status = _git_text(repo, "status", "--porcelain")
    facts["dirty"] = bool(status)
    facts["dirty_count"] = len(status.splitlines()) if status else 0
    facts["readme_title"], facts["readme_summary"] = _readme(repo)
    facts["recipes"] = _just_recipes(repo)
    package = _package_json(repo)
    facts["description"] = str(package.get("description") or "")
    cargo = _cargo_package(repo)
    cargo_text = cargo.pop("text", "")
    facts["verify"] = _detect_verify(repo, facts["recipes"], package)
    facts["build"] = _detect_build(repo, facts["recipes"], package)
    facts["family_deps"] = _family_deps(repo, package, cargo_text)

    for name in ("Cargo.toml", "package.json", "pyproject.toml"):
        if (repo / name).exists():
            facts["manifests"].append(name)

    for line in _git_text(repo, "log", "-3", "--format=%h %ad %s", "--date=short").splitlines():
        facts["recent"].append(line)

    return facts

def _cmdline(items: list[str]) -> str:
    return ", ".join(f"`{item}`" for item in items) if items else "(none detected)"

def render_brief(facts: dict) -> str:
    lines = [f"# Agent brief — {facts['repo_name']}", ""]

    if not facts["is_git"]:
        return "\n".join(lines + ["Not a git checkout. Stop and ask for the repository path."]) + "\n"

    lines+= [f"- repo: `{facts['path']}`", f"- origin: {facts['origin'] or '(no origin)'}", f"- branch: `{facts['branch']}` @ `{facts['head']}` ({facts['head_date']})", f"- state: {'dirty (' + str(facts['dirty_count']) + ' files)' if facts['dirty'] else 'clean'}", f"- checkout: {'worktree' if facts['worktree'] else 'main checkout (read-only)'}", f"- what: {facts['description'] or facts['readme_title'] or facts['name']}"]

    if facts["readme_summary"]:
        lines.append(f"- summary: {facts['readme_summary']}")

    lines += ["", "## Read first"]
    first = []

    if facts["agents"]:
        first.append("`AGENTS.md`")

    first += ["`README.md`", "`justfile`"] if facts["justfile"] else ["`README.md`"]

    for name in facts["manifests"]:
        first.append(f"`{name}`")

    lines += [f"- {item}" for item in first] or ["- (no repo docs found; ask the owner)"]
    lines += ["", "## Build and verify", f"- build: {_cmdline(facts['build'])}", f"- verify: {_cmdline(facts['verify'])}"]

    if facts["family_deps"]:
        lines.append(f"- family deps: {', '.join(facts['family_deps'])}")

    lines += ["", "## Do not touch", "- the main checkout" if not facts["worktree"] else "- any path outside the worktree", "- `_secure/` (credentials never enter the tree)", "- `node_modules/`, `target/`, `dist/`, `.git/`", "- release/version lines unless the packet owns a release lane", "", "## Ask before"]

    ask = ["an irreversible action (delete, force push, history rewrite)", "a cross-repo or cross-layer change", "a release/version bump", "a frozen repo or a contract change"]

    if not facts["verify"]:
        ask.append("no fast verify command exists — say so instead of guessing")

    lines += [f"- {item}" for item in ask]
    lines += ["", "## Next", "- `celestia-devtools agent doctor`", "- `celestia-devtools agent packet --goal ... --scope ...`", "- keep the packet and handoff with the task; do not rely on chat memory", ""]

    return "\n".join(lines)

def doctor_checks(facts: dict) -> list[tuple[str, str]]:
    checks = []

    if not facts["is_git"]:
        if facts.get("git_error"):
            return [("BLOCK", "git probe failed: " + facts["git_error"])]

        return [("BLOCK", "not a git checkout")]

    checks.append(("OK", f"git checkout {facts['path']}"))

    if facts["head"] and facts["branch"]:
        checks.append(("OK", f"HEAD {facts['head']} on {facts['branch']}"))
    else:
        checks.append(("BLOCK", "git probe returned no HEAD; create an initial commit"))

    if not facts["origin"]:
        checks.append(("WARN", "no origin remote"))

    if facts["worktree"] and (facts["branch"] in TRUNK_NAMES):
        checks.append(("WARN", "worktree is on trunk; create a feature branch"))

    if facts["dirty"]:
        checks.append(("WARN", f"dirty tree ({facts['dirty_count']} files)"))

    if not facts["agents"]:
        checks.append(("NOTE", "no local AGENTS.md; workspace rules still apply"))

    if facts["verify"]:
        checks.append(("NOTE", "verify command configured (doctor does not run it): " + ", ".join(facts["verify"])))
    else:
        checks.append(("WARN", "no fast verify command detected"))

    if facts["worktree"]:
        checks.append(("OK", "isolated worktree"))
    else:
        checks.append(("NOTE", "main checkout is read-only; create a worktree before editing"))

    if not facts["caches"]["node_modules"] and not facts["caches"]["target"]:
        checks.append(("NOTE", "no warm cache; first build may be slow"))
    else:
        warm = [name for name, present in facts["caches"].items() if present]
        checks.append(("NOTE", "warm cache: " + ", ".join(warm)))

    return checks

def doctor_status(checks: list[tuple[str, str]]) -> str:
    if any(level == "BLOCK" for level, _ in checks):
        return "BLOCKED"

    if any(level == "WARN" for level, _ in checks):
        return "DEGRADED"

    return "READY"

def render_doctor(facts: dict, checks: list[tuple[str, str]]) -> str:
    status = doctor_status(checks)
    lines = [f"{status} — {facts['path']}"]

    for level, message in checks:
        lines.append(f"{level}: {message}")

    if status == "BLOCKED":
        lines.append("Next: do not edit. Ask the user for a valid checkout.")
    elif status == "DEGRADED":
        lines.append("Next: proceed only with the warnings above in the packet or handoff.")
    else:
        lines.append("Next: `celestia-devtools agent packet --goal ...`")

    return "\n".join(lines) + "\n"

def _load_mapping(path: Path) -> dict:
    text = _read_text(path, 200000)

    if not text.strip():
        raise ValueError(f"empty file: {path}")

    if text.lstrip().startswith(("{", "[")):
        data = json.loads(text)
    else:
        blocks = re.findall(r"```ya?ml\s*\n(.*?)```", text, re.S)
        candidates = blocks + [text]
        data = None

        for candidate in candidates:
            try:
                parsed = yaml.safe_load(candidate)
            except yaml.YAMLError:
                continue

            if isinstance(parsed, dict):
                data = parsed
                break

        if data is None:
            raise ValueError(f"no YAML mapping found in {path}")

    if not isinstance(data, dict):
        raise ValueError(f"expected a mapping/object in {path}")

    return data

def _read_mapping_or_fail(path: str) -> tuple[dict | None, int]:
    candidate = Path(path)

    if not candidate.exists():
        print(f"error: file not found: {path}", file = sys.stderr)

        return None, 1

    try:
        return _load_mapping(candidate), 0
    except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file = sys.stderr)

        return None, 1

def _print_errors(errors: list[str]) -> None:
    for error in errors:
        print(f"error: {error}", file = sys.stderr)

def render_handoff(facts: dict, args: argparse.Namespace) -> str:
    changed = _git_text(Path(facts["path"]), "status", "--short").splitlines()
    diff = _git_text(Path(facts["path"]), "diff", "--stat").splitlines()
    staged = _git_text(Path(facts["path"]), "diff", "--cached", "--stat").splitlines()
    confidence = {"confidence": args.confidence, "verified": args.verified or [], "not_verified": args.not_verified or [], "assumptions": args.assumption or [], "next_check": args.next_check or []}
    lines = [f"# Handoff — {facts['repo_name']}", "", f"- branch: `{facts['branch']}`", f"- head: `{facts['head']}`", f"- state: {'dirty' if facts['dirty'] else 'clean'}", "", "## Changed"]

    if changed:
        lines += [f"- {item}" for item in changed]
    elif diff or staged:
        lines += [f"- {item}" for item in (diff + staged)]
    else:
        lines.append("- (no working-tree changes)")

    lines += ["", "## Diff stat"]
    untracked = any(item.startswith("??") for item in changed)

    if diff:
        lines += [f"- {item}" for item in diff]
    elif staged:
        lines.append("- (no unstaged tracked diff; see Staged diff stat)")
    elif untracked:
        lines.append("- (no tracked diff; untracked files are listed above)")
    else:
        lines.append("- (no changes)")

    if staged:
        lines += ["", "## Staged diff stat"] + [f"- {item}" for item in staged]

    lines += ["", "## Next", f"- {args.next_step or '(fill the next step)'}", "", "## Blocked", f"- {args.blocked or '(not blocked)'}", "", "## Confidence", "```yaml", contracts.confidence_to_text(confidence).rstrip(), "```", ""]

    return "\n".join(lines)

def cmd_brief(args: argparse.Namespace) -> int:
    facts = collect_facts(Path(args.repo))

    if args.json:
        print(json.dumps(facts, ensure_ascii = False, indent = 2))
    else:
        print(render_brief(facts), end = "")

    return 0

def cmd_doctor(args: argparse.Namespace) -> int:
    facts = collect_facts(Path(args.repo))
    checks = doctor_checks(facts)
    status = doctor_status(checks)

    if args.json:
        print(json.dumps({"status": status, "facts": facts, "checks": [{"level": level, "message": message} for level, message in checks]}, ensure_ascii = False, indent = 2))
    else:
        print(render_doctor(facts, checks), end = "")

    if status == "BLOCKED":
        return 1

    if args.strict and (status != "READY"):
        return 1

    return 0

def cmd_packet(args: argparse.Namespace) -> int:
    if args.schema:
        print(json.dumps(contracts.packet_schema(), ensure_ascii = False, indent = 2))

        return 0

    if args.template:
        facts = collect_facts(Path(args.repo))
        data = {"goal": "", "repo": facts["repo_name"], "worktree": "", "branch": "", "scope": [], "non_goals": [], "acceptance": [], "verify": facts["verify"], "rollback": "", "timebox": "90m", "ask_if": [], "owner": "", "context": []}
        print(contracts.packet_to_text(data), end = "")

        return 0

    if args.check:
        data, code = _read_mapping_or_fail(args.check)

        if (code != 0) or (data is None):
            return code

        errors = contracts.validate_packet(data)

        if errors:
            _print_errors(errors)

            return 1

        print("ok: task packet")

        return 0

    if not args.goal:
        print("error: either --goal (create), --template, --schema, or --check FILE is required", file = sys.stderr)

        return 2

    repo = Path(args.repo).resolve()
    facts = collect_facts(repo)
    verify = args.verify or facts["verify"]
    data = {"goal": args.goal, "repo": facts["repo_name"], "worktree": args.worktree or (facts["path"] if facts["worktree"] else ""), "branch": args.branch or (facts["branch"] if facts["worktree"] else ""), "scope": args.scope or [], "non_goals": args.non_goal or [], "acceptance": args.accept or [], "verify": verify, "rollback": args.rollback or "discard the worktree and branch; the main checkout is untouched", "timebox": args.timebox, "ask_if": args.ask_if or ["an irreversible action", "a cross-repo or cross-layer change", "a release/version bump"], "owner": args.owner or "", "context": args.context or []}
    errors = contracts.validate_packet(data)

    if errors:
        _print_errors(errors)

        return 1

    text = contracts.packet_to_text(data)

    if args.out:
        Path(args.out).write_text(text, encoding = "utf-8")
        print(f"wrote {args.out}")
    elif args.json:
        print(json.dumps(data, ensure_ascii = False, indent = 2))
    else:
        print(text, end = "")

    return 0

def cmd_handoff(args: argparse.Namespace) -> int:
    facts = collect_facts(Path(args.repo))

    if not facts["is_git"]:
        if facts.get("git_error"):
            print(f"error: not a git checkout ({facts['git_error']})", file = sys.stderr)
        else:
            print("error: not a git checkout", file = sys.stderr)

        return 1

    if not facts["head"]:
        print("error: git has no HEAD commit", file = sys.stderr)

        return 1

    confidence_level = args.confidence

    if confidence_level is None:
        confidence_level = "medium" if (args.verified or args.not_verified or args.assumption) else "low"

        if (confidence_level == "low") and not (args.not_verified or args.assumption):
            args.not_verified = ["no evidence recorded"]

    args.confidence = confidence_level
    confidence = {"confidence": confidence_level, "verified": args.verified or [], "not_verified": args.not_verified or [], "assumptions": args.assumption or [], "next_check": args.next_check or []}
    errors = contracts.validate_confidence(confidence)

    if errors:
        _print_errors(errors)

        return 1

    text = render_handoff(facts, args)

    if args.out:
        Path(args.out).write_text(text, encoding = "utf-8")
        print(f"wrote {args.out}")
    elif args.json:
        print(json.dumps({"facts": facts, "confidence": confidence, "handoff": text}, ensure_ascii = False, indent = 2))
    else:
        print(text, end = "")

    return 0

def cmd_confidence(args: argparse.Namespace) -> int:
    if args.schema:
        print(json.dumps(contracts.confidence_schema(), ensure_ascii = False, indent = 2))

        return 0

    if args.template:
        print(contracts.CONFIDENCE_TEMPLATE, end = "")

        return 0

    if not args.check:
        print("error: either --check FILE, --template, or --schema is required", file = sys.stderr)

        return 2

    data, code = _read_mapping_or_fail(args.check)

    if (code != 0) or (data is None):
        return code

    errors = contracts.validate_confidence(data)

    if errors:
        _print_errors(errors)

        return 1

    print("ok: confidence block")

    return 0

def cmd_prompt(args: argparse.Namespace) -> int:
    packet = None
    facts = None

    if args.packet:
        packet, code = _read_mapping_or_fail(args.packet)

        if (code != 0) or (packet is None):
            return code

        errors = contracts.validate_packet(packet)

        if errors:
            _print_errors(errors)

            return 1

    if args.repo:
        facts = collect_facts(Path(args.repo))

    prompt = contracts.render_prompt(args.role, packet, facts)

    if args.json:
        print(json.dumps({"role": args.role, "prompt": prompt, "packet": packet, "facts": facts}, ensure_ascii = False, indent = 2))
    elif args.out:
        Path(args.out).write_text(prompt, encoding = "utf-8")
        print(f"wrote {args.out}")
    else:
        print(prompt, end = "")

    return 0

def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False

def _is_git_checkout(path: Path) -> bool:
    try:
        return (path / ".git").exists()
    except OSError:
        return False

def _workspace_root() -> Path:
    env = os.environ.get("CELESTIA_WORKSPACE")

    if env:
        return Path(env).expanduser().resolve()

    current = Path.cwd().resolve()

    for candidate in [current, *current.parents]:
        if (candidate / "_ledger").is_dir():
            try:
                children = list(candidate.iterdir())
            except OSError:
                continue

            has_repo = any(_is_git_checkout(child) for child in children if _safe_is_dir(child))

            if has_repo:
                return candidate

    return current

def cmd_fleet(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser().resolve() if args.root else _workspace_root()
    rows = []

    if root.is_dir():
        try:
            children = sorted(root.iterdir())
        except OSError as exc:
            print(f"error: cannot read {root}: {exc}", file = sys.stderr)

            return 1

        for child in children:
            if not _safe_is_dir(child) or child.name.startswith((".", "_")) or (child.name in ("lost+found", "node_modules")):
                continue

            if not _is_git_checkout(child):
                continue

            try:
                facts = collect_facts(child)
            except OSError:
                continue

            checks = doctor_checks(facts)
            rows.append({"facts": facts, "status": doctor_status(checks)})

            if args.limit and (len(rows) >= args.limit):
                break

    if args.json:
        print(json.dumps({"root": str(root), "repos": rows}, ensure_ascii = False, indent = 2))

        return 0

    if not rows:
        print(f"no git checkouts under {root}")

        return 0

    print(f"fleet readiness — {root} ({len(rows)} repos)")
    print(f"{'status':10s} {'repo':28s} {'branch':18s} {'HEAD':9s} {'dirty':5s} {'agents':6s} verify")
    print("-" * 110)

    for row in rows:
        facts = row["facts"]
        verify = ", ".join(facts["verify"]) or "-"
        print(f"{row['status']:10s} {facts['repo_name'][:28]:28s} {facts['branch'][:18]:18s} {facts['head']:9s} {str(facts['dirty_count']):5s} {('yes' if facts['agents'] else 'no'):6s} {verify}")

    counts = {"READY": 0, "DEGRADED": 0, "BLOCKED": 0}

    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1

    print("-" * 110)
    print("summary: " + ", ".join(f"{key}={value}" for key, value in counts.items()))

    return 0

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog = "celestia-devtools agent", description = "Runtime-neutral agent confidence kit: brief, packet, doctor, handoff, confidence, prompt, fleet.")
    sub = parser.add_subparsers(dest = "command", required = True)
    brief = sub.add_parser("brief", help = "One-page context an agent needs before editing")
    brief.add_argument("--repo", default = ".", help = "repository path (default: cwd)")
    brief.add_argument("--json", action = "store_true", help = "emit JSON instead of Markdown")
    brief.set_defaults(func = cmd_brief)
    doctor = sub.add_parser("doctor", help = "Pre-flight the repo/worktree")
    doctor.add_argument("--repo", default = ".", help = "repository path (default: cwd)")
    doctor.add_argument("--json", action = "store_true", help = "emit JSON instead of text")
    doctor.add_argument("--strict", action = "store_true", help = "exit 1 on DEGRADED as well as BLOCKED")
    doctor.set_defaults(func = cmd_doctor)
    packet = sub.add_parser("packet", help = "Create, validate or schema a task packet")
    packet.add_argument("--repo", default = ".", help = "repository path (default: cwd)")
    packet.add_argument("--goal")
    packet.add_argument("--scope", action = "append", default = [], help = "scope entry (repeatable)")
    packet.add_argument("--non-goal", action = "append", default = [], help = "non-goal (repeatable)")
    packet.add_argument("--accept", action = "append", default = [], help = "acceptance criterion (repeatable)")
    packet.add_argument("--verify", action = "append", default = [], help = "verify command (repeatable; defaults to detected)")
    packet.add_argument("--rollback", help = "rollback instruction")
    packet.add_argument("--timebox", default = "90m", help = "timebox (default: 90m)")
    packet.add_argument("--ask-if", action = "append", default = [], help = "ask trigger (repeatable)")
    packet.add_argument("--owner", default = "", help = "owner identity")
    packet.add_argument("--context", action = "append", default = [], help = "context link (repeatable)")
    packet.add_argument("--worktree", default = "", help = "worktree path")
    packet.add_argument("--branch", default = "", help = "branch name")
    packet.add_argument("--out", help = "write the packet to this file")
    packet.add_argument("--json", action = "store_true", help = "emit JSON")
    packet.add_argument("--check", help = "validate an existing packet file")
    packet.add_argument("--template", action = "store_true", help = "print a prefilled template")
    packet.add_argument("--schema", action = "store_true", help = "print the JSON Schema")
    packet.set_defaults(func = cmd_packet)
    handoff = sub.add_parser("handoff", help = "Produce a handoff block from the current git state")
    handoff.add_argument("--repo", default = ".", help = "repository path (default: cwd)")
    handoff.add_argument("--verified", action = "append", default = [], help = "verified command/check (repeatable)")
    handoff.add_argument("--not-verified", action = "append", default = [], help = "not verified item (repeatable)")
    handoff.add_argument("--assumption", action = "append", default = [], help = "assumption (repeatable)")
    handoff.add_argument("--next-check", action = "append", default = [], help = "next check (repeatable)")
    handoff.add_argument("--next-step", help = "next step after this handoff")
    handoff.add_argument("--blocked", help = "what blocks completion")
    handoff.add_argument("--confidence", default = None, choices = list(contracts.CONFIDENCE_LEVELS))
    handoff.add_argument("--out", help = "write the handoff to this file")
    handoff.add_argument("--json", action = "store_true", help = "emit JSON")
    handoff.set_defaults(func = cmd_handoff)
    confidence = sub.add_parser("confidence", help = "Validate a confidence block")
    confidence.add_argument("--check", help = "validate this YAML/JSON/Markdown file")
    confidence.add_argument("--template", action = "store_true", help = "print a template")
    confidence.add_argument("--schema", action = "store_true", help = "print the JSON Schema")
    confidence.set_defaults(func = cmd_confidence)
    prompt = sub.add_parser("prompt", help = "Render the lead/implementer/reviewer prompt")
    prompt.add_argument("--role", required = True, choices = ["lead", "implementer", "reviewer"])
    prompt.add_argument("--packet", help = "task packet file (YAML/JSON/Markdown)")
    prompt.add_argument("--repo", help = "repository path to include in the prompt")
    prompt.add_argument("--out", help = "write the prompt to this file")
    prompt.add_argument("--json", action = "store_true", help = "emit JSON")
    prompt.set_defaults(func = cmd_prompt)
    fleet = sub.add_parser("fleet", help = "Read-only readiness table over sibling repos")
    fleet.add_argument("--root", help = "workspace root (default: auto-detect)")
    fleet.add_argument("--limit", type = int, default = 0, help = "max repos (0 = all)")
    fleet.add_argument("--json", action = "store_true", help = "emit JSON")
    fleet.set_defaults(func = cmd_fleet)

    return parser

def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    return int(args.func(args) or 0)

if __name__ == "__main__":
    sys.exit(main())
