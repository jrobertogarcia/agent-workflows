"""Opt-in and word-boundary near-miss detection for orchestrate runs."""

from __future__ import annotations

import re
from typing import Any

OPT_IN_FLAGS = frozenset({"unattended", "stacked", "full"})
OPT_IN_COMMAND_RE = re.compile(
    r"^\s*(?:[/\$]|[^\s:]+:)orchestrate(?:\s+(.*))?$",
    re.IGNORECASE,
)
ANSWERS_HEADING_RE = re.compile(r"^\s*##\s+Answers\s*$", re.IGNORECASE)
LEADING_UNATTENDED_RE = re.compile(r"^\s*unattended\b", re.IGNORECASE)
NEAR_MISS_VARIANT_RE = re.compile(
    r"\b(?:unn?-?at+en[dt][a-z-]*|un\s+at+en[dt][a-z-]*|non-?attended|not\s+attended)\b",
    re.IGNORECASE,
)


def _leading_command_flags(line: str) -> set[str]:
    match = OPT_IN_COMMAND_RE.match(line)
    if not match:
        return set()
    remainder = match.group(1) or ""
    flags: set[str] = set()
    for token in remainder.split():
        lowered = token.lower()
        if lowered in OPT_IN_FLAGS:
            flags.add(lowered)
        else:
            break
    return flags


def _standalone_line_flags(line: str) -> set[str]:
    tokens = line.strip().lower().split()
    if tokens and all(token in OPT_IN_FLAGS for token in tokens):
        return set(tokens)
    return set()


def detect_unattended(text: str) -> dict[str, Any]:
    """Classify input text for unattended opt-in/near-miss and escalation opt-ins."""
    empty_result: dict[str, Any] = {
        "status": "none",
        "matched_line": None,
        "reason": None,
        "unattended": False,
        "escalation": None,
        "escalation_matched_line": None,
        "escalation_reason": None,
    }
    if not isinstance(text, str) or not text.strip():
        return empty_result

    lines_above_answers: list[str] = []
    for line in text.splitlines():
        if ANSWERS_HEADING_RE.match(line):
            break
        lines_above_answers.append(line)

    first_paragraph: list[str] = []
    in_paragraph = False
    for line in lines_above_answers:
        if line.strip():
            in_paragraph = True
            first_paragraph.append(line)
        elif in_paragraph:
            break

    if not first_paragraph:
        return empty_result

    status = "none"
    matched_line: str | None = None
    reason: str | None = None
    escalation: str | None = None
    escalation_matched_line: str | None = None
    escalation_reason: str | None = None

    def _record_flags(flags: set[str], line_text: str, source_reason: str) -> None:
        nonlocal status, matched_line, reason, escalation, escalation_matched_line, escalation_reason
        stripped = line_text.strip()
        if "unattended" in flags and status != "opt_in":
            status = "opt_in"
            matched_line = stripped
            reason = source_reason
        if "full" in flags and escalation != "full":
            escalation = "full"
            escalation_matched_line = stripped
            escalation_reason = source_reason
        elif "stacked" in flags and escalation is None:
            escalation = "stacked"
            escalation_matched_line = stripped
            escalation_reason = source_reason

    first_line = first_paragraph[0]
    cmd_flags = _leading_command_flags(first_line)
    if cmd_flags:
        _record_flags(cmd_flags, first_line, "command_opt_in")

    for line in first_paragraph:
        standalone_flags = _standalone_line_flags(line)
        if standalone_flags:
            _record_flags(standalone_flags, line, "standalone_first_paragraph")

    if status != "opt_in":
        for line in lines_above_answers:
            if LEADING_UNATTENDED_RE.match(line):
                status = "near_miss"
                matched_line = line.strip()
                reason = "leading_unattended_above_answers"
                break

    if status == "none":
        for line in first_paragraph:
            if NEAR_MISS_VARIANT_RE.search(line):
                status = "near_miss"
                matched_line = line.strip()
                reason = "first_paragraph_variant"
                break

    return {
        "status": status,
        "matched_line": matched_line,
        "reason": reason,
        "unattended": status == "opt_in",
        "escalation": escalation,
        "escalation_matched_line": escalation_matched_line,
        "escalation_reason": escalation_reason,
    }
