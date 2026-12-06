#!/usr/bin/env python3
"""Runtime-neutral contracts for the agent confidence kit.

The kit is deliberately small and plain: a task packet, a repo brief, a
pre-flight report, a handoff block, and a confidence block.  Every artifact is
YAML/JSON/Markdown so two runtimes can share them without importing this
package: DSH agents can paste the rendered prompt into a subagent brief, and
entelecheia can validate the same packet/confidence fields from its own
prompt and reflection layers (its reflection service already carries a
``confidence`` float; the three levels here are the human-readable front of
that same idea).

Nothing here knows about DSH, entelecheia, git, or the filesystem beyond the
schemas and renderers.  The CLI in :mod:`celestia_devtools.agent.kit` is one
implementation; the contracts are the product.

Division of labour between the two halves of a contract: the ``validate_*``
functions are the kit's enforcement path, and the ``*_schema`` functions
publish the same rules to external runtimes that validate on their side.
They are kept in lockstep by tests that assert field by field, not by a
shared implementation — a schema change without the matching validator
change (or the reverse) is exactly what those tests exist to catch.
"""

from __future__ import annotations
import json
from typing import Any

PACKET_REQUIRED = ("goal", "repo", "scope", "acceptance", "verify", "rollback")
PACKET_FIELDS = ("goal", "repo", "worktree", "branch", "scope", "non_goals", "acceptance", "verify", "rollback", "timebox", "ask_if", "owner", "context")
CONFIDENCE_LEVELS = ("high", "medium", "low")
CONFIDENCE_FIELDS = ("confidence", "verified", "not_verified", "assumptions", "next_check")

PACKET_TEMPLATE = """# Task Packet — one unit of work, one worktree, one branch
goal: ""
repo: ""
worktree: ""
branch: ""
scope: []
non_goals: []
acceptance: []
verify: []
rollback: ""
timebox: ""
ask_if: []
owner: ""
context: []
"""

CONFIDENCE_TEMPLATE = """# Confidence Block — what was verified, what was not, what was assumed
confidence: low
verified: []
not_verified:
  - (fill the check you did not run)
assumptions:
  - (fill the assumption you made)
next_check: []
"""

def packet_schema() -> dict:
    """Return the JSON Schema for a task packet.

    A published contract for external runtimes, not the enforcement path:
    :func:`validate_packet` decides what the kit itself accepts.  Blank list
    entries are rejected here by the item ``pattern`` for the same reason
    they are rejected there.
    """
    return {"type": "object", "additionalProperties": False, "required": list(PACKET_REQUIRED), "properties": {"goal": {"type": "string", "minLength": 1, "pattern": "\\S"}, "repo": {"type": "string", "minLength": 1, "pattern": "\\S"}, "worktree": {"type": "string"}, "branch": {"type": "string"}, "scope": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": "\\S"}, "minItems": 1}, "non_goals": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": "\\S"}}, "acceptance": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": "\\S"}, "minItems": 1}, "verify": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": "\\S"}, "minItems": 1}, "rollback": {"type": "string", "minLength": 1, "pattern": "\\S"}, "timebox": {"type": "string"}, "ask_if": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": "\\S"}}, "owner": {"type": "string"}, "context": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": "\\S"}}}}

def confidence_schema() -> dict:
    """Return the JSON Schema for a confidence block.

    The item ``pattern`` carries the blank rule (an entry must have visible
    content); the ``allOf`` arms carry only cardinality — which evidence list
    must be non-empty for the block's level.  Enforcement lives in
    :func:`validate_confidence`.
    """
    return {"type": "object", "additionalProperties": False, "required": list(CONFIDENCE_FIELDS[: 4]), "properties": {"confidence": {"type": "string", "enum": list(CONFIDENCE_LEVELS)}, "verified": {"type": "array", "items": {"type": "string", "pattern": "\\S"}}, "not_verified": {"type": "array", "items": {"type": "string", "pattern": "\\S"}}, "assumptions": {"type": "array", "items": {"type": "string", "pattern": "\\S"}}, "next_check": {"type": "array", "items": {"type": "string", "pattern": "\\S"}}}, "allOf": [{"if": {"properties": {"confidence": {"const": "high"}}}, "then": {"properties": {"verified": {"minItems": 1}}}}, {"if": {"properties": {"confidence": {"const": "low"}}}, "then": {"anyOf": [{"properties": {"not_verified": {"minItems": 1}}}, {"properties": {"assumptions": {"minItems": 1}}}]}}, {"if": {"properties": {"confidence": {"const": "medium"}}}, "then": {"anyOf": [{"properties": {"verified": {"minItems": 1}}}, {"properties": {"not_verified": {"minItems": 1}}}, {"properties": {"assumptions": {"minItems": 1}}}]}}]}

def _as_list(value: Any) -> list[str]:
    if value is None:
        return []

    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]

    if isinstance(value, str):
        return [part.strip() for part in value.splitlines() if part.strip()]

    return [str(value)]

def validate_packet(data: Any) -> list[str]:
    """Return a list of human-readable errors; an empty list means valid."""

    if not isinstance(data, dict):
        return ["packet must be a mapping/object"]

    errors = []

    for field in PACKET_REQUIRED:
        value = data.get(field)

        if (value is None) or (isinstance(value, str) and not value.strip()):
            errors.append(f"missing required field: {field}")

    for field in ("goal", "repo", "rollback"):
        if (field in data) and not isinstance(data[field], str):
            errors.append(f"{field} must be a string")

    for field in ("worktree", "branch", "timebox", "owner"):
        if (field in data) and not isinstance(data[field], str):
            errors.append(f"{field} must be a string")

    for field in ("scope", "non_goals", "acceptance", "verify", "ask_if", "context"):
        value = data.get(field)

        if field not in data:
            continue

        if not isinstance(value, list):
            errors.append(f"{field} must be a list of strings")
        elif not all(isinstance(item, str) for item in value):
            errors.append(f"{field} entries must be strings")
        elif any(not item.strip() for item in value):
            errors.append(f"{field} entries must not be blank")
        elif (field in ("scope", "acceptance", "verify")) and not _as_list(value):
            errors.append(f"{field} must not be empty")

    unknown = sorted(str(key) for key in set(data) - set(PACKET_FIELDS))

    if unknown:
        errors.append("unknown field(s): " + ", ".join(unknown))

    return errors

def validate_confidence(data: Any) -> list[str]:
    """Return a list of human-readable errors; an empty list means valid."""

    if not isinstance(data, dict):
        return ["confidence block must be a mapping/object"]

    errors = []

    for field in ("confidence", "verified", "not_verified", "assumptions"):
        if field not in data:
            errors.append(f"missing required field: {field}")

    level = str(data.get("confidence", "")).strip()

    if level not in CONFIDENCE_LEVELS:
        errors.append("confidence must be one of: " + ", ".join(CONFIDENCE_LEVELS))

    for field in ("verified", "not_verified", "assumptions", "next_check"):
        value = data.get(field)

        if field not in data:
            continue

        if not isinstance(value, list):
            errors.append(f"{field} must be a list of strings")
        elif not all(isinstance(item, str) for item in value):
            errors.append(f"{field} entries must be strings")
        elif any(not item.strip() for item in value):
            errors.append(f"{field} entries must not be blank")

    verified = _as_list(data.get("verified"))
    not_verified = _as_list(data.get("not_verified"))
    assumptions = _as_list(data.get("assumptions"))

    if (level == "high") and not verified:
        errors.append("high confidence requires at least one verified command")

    if (level == "low") and not (not_verified or assumptions):
        errors.append("low confidence must name what is unverified or assumed")

    if (level == "medium") and not (verified or not_verified or assumptions):
        errors.append("medium confidence must record what was and was not checked")

    unknown = sorted(str(key) for key in set(data) - set(CONFIDENCE_FIELDS))

    if unknown:
        errors.append("unknown field(s): " + ", ".join(unknown))

    return errors

def packet_to_text(data: dict) -> str:
    """Render a packet as stable YAML without depending on PyYAML's ordering."""
    lines = ["# Task Packet — one unit of work, one worktree, one branch"]

    for field in PACKET_FIELDS:
        if field not in data:
            continue

        value = data[field]

        if isinstance(value, list):
            if not value:
                lines.append(f"{field}: []")
            else:
                lines.append(f"{field}:")
                lines.extend(f"  - {_yaml_scalar(item)}" for item in value)
        else:
            lines.append(f"{field}: {_yaml_scalar(value)}")

    return "\n".join(lines) + "\n"

def confidence_to_text(data: dict) -> str:
    """Render a confidence block as stable YAML."""
    lines = []

    for field in CONFIDENCE_FIELDS:
        if field not in data:
            continue

        value = data[field]

        if isinstance(value, list):
            if not value:
                lines.append(f"{field}: []")
            else:
                lines.append(f"{field}:")
                lines.extend(f"  - {_yaml_scalar(item)}" for item in value)
        else:
            lines.append(f"{field}: {_yaml_scalar(value)}")

    return "\n".join(lines) + "\n"

def _yaml_scalar(value: Any) -> str:
    text = str(value)

    if text == "":
        return '""'

    if any(ch in text for ch in (":", "#", "{", "}", "[", "]", ",", "&", "*", "?", "|", ">", "!", "%", "@", "`", "\n")):
        return json.dumps(text, ensure_ascii = False)

    if (text.strip() != text) or (text.lower() in ("true", "false", "null", "yes", "no", "on", "off")):
        return json.dumps(text, ensure_ascii = False)

    return text

def render_lead_prompt(packet: dict | None, facts: dict | None) -> str:
    """Prompt for the agent that owns a multi-step objective."""
    header = "You are the lead agent for one objective. You coordinate; you do not merge unreviewed work."
    body = [header, "", "Before dispatch:", "1. Read the task packet. If a required field is missing or ambiguous, stop and ask the user; do not fill it by guessing.", "2. Run the pre-flight (`agent doctor`) on the repo. Do not dispatch an implementer on a BLOCKED repo.", "3. One worktree, one branch, one owner. Never let two agents share a worktree.", "4. Dispatch one implementer with the packet and the brief. Same-domain work goes out serially.", "", "After the implementer returns:", "5. Require a handoff: changed, verified, not_verified, assumptions, next, blocked, confidence.", "6. Dispatch an independent reviewer against the diff and the packet. The reviewer must not trust the implementer's summary.", "7. Merge only when the project's verification bar is met; an S0 finding blocks merge regardless of rounds.", "8. If the implementer reports blocked, do not re-dispatch the same packet unchanged; fix the packet, the context, or the scope first.", "", "The packet and the repo brief are the only shared state. Keep them current."]

    if packet:
        body += ["", "## Task packet", "", packet_to_text(packet).rstrip()]

    if facts:
        body += ["", "## Repo at a glance", "", f"- repo: {facts.get('path', '?')}", f"- branch: {facts.get('branch', '?')} @ {facts.get('head', '?')}", f"- verify: {', '.join(facts.get('verify') or ['(none detected)'])}", f"- agents: {'yes' if facts.get('agents') else 'no'}", f"- state: {'dirty' if facts.get('dirty') else 'clean'}"]

    return "\n".join(body) + "\n"

def render_implementer_prompt(packet: dict | None, facts: dict | None) -> str:
    """Prompt for the agent that edits code inside one worktree."""
    body = ["You are an implementer. Work only inside the worktree named in the packet; never edit the main checkout.", "", "Before editing, answer these five questions. If you cannot answer one, stop and report blocked:", "1. What is the goal and what is explicitly out of scope?", "2. Which files/modules will you change, and who depends on them?", "3. How will you know it works in under ten minutes?", "4. If it breaks, how do you roll back?", "5. When must you ask the user instead of deciding?", "", "Rules:", "- Stay inside `scope`; do not fix unrelated things.", "- Prefer the smallest reversible change; never run destructive commands.", "- Run the `verify` command before claiming completion.", "- If you fail twice on the same error, stop and report what you tried, what you assumed, and what you need.", "- Report a handoff with changed / verified / not_verified / assumptions / next / blocked / confidence. Do not claim more than you checked."]

    if packet:
        body += ["", "## Task packet", "", packet_to_text(packet).rstrip()]

    if facts:
        body += ["", "## Repo at a glance", "", f"- repo: {facts.get('path', '?')}", f"- branch: {facts.get('branch', '?')} @ {facts.get('head', '?')}", f"- verify: {', '.join(facts.get('verify') or ['(none detected — stop and ask)'])}", f"- family deps: {', '.join(facts.get('family_deps') or ['(none detected)'])}"]

    return "\n".join(body) + "\n"

def render_reviewer_prompt(packet: dict | None, facts: dict | None) -> str:
    """Prompt for the independent reviewer."""
    body = ["You are an independent reviewer. Do not trust the implementer's summary.", "", "Review the diff against the task packet:", "1. Read the packet, the diff, and the handoff.", "2. Run the verify command yourself; do not accept a pasted log as proof.", "3. Check scope: did the diff change anything outside `scope`?", "4. Check acceptance: is every criterion actually met, or merely asserted?", "5. Check rollback: is there a real way back, or just a sentence?", "6. Check confidence: does the handoff's `verified` list match what the diff can support?", "", "Report findings as S0 (blocks merge), S1 (must fix), S2 (should fix), S3 (note). A clean review is not a courtesy; it is a claim you must be able to defend."]

    if packet:
        body += ["", "## Task packet", "", packet_to_text(packet).rstrip()]

    if facts:
        body += ["", "## Repo at a glance", "", f"- repo: {facts.get('path', '?')}", f"- verify: {', '.join(facts.get('verify') or ['(none detected — say so)'])}"]

    return "\n".join(body) + "\n"

def render_prompt(role: str, packet: dict | None, facts: dict | None) -> str:
    if role == "lead":
        return render_lead_prompt(packet, facts)

    if role == "implementer":
        return render_implementer_prompt(packet, facts)

    if role == "reviewer":
        return render_reviewer_prompt(packet, facts)

    raise ValueError(f"unknown role: {role}")
