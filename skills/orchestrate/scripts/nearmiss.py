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
    result: dict[str, Any] = {
        "status": "none",
        "matched_line": None,
        "reason": None,
        "unattended": False,
        "escalation": None,
        "escalation_matched_line": None,
        "escalation_reason": None,
    }
    if not isinstance(text, str) or not text.strip():
        return result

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
        return result

    sources: list[tuple[set[str], str, str]] = [
        (_leading_command_flags(first_paragraph[0]), first_paragraph[0], "command_opt_in"),
        *[
            (_standalone_line_flags(line), line, "standalone_first_paragraph")
            for line in first_paragraph
        ],
    ]
    for flags, line_text, source_reason in sources:
        if not flags:
            continue
        stripped = line_text.strip()
        if "unattended" in flags and result["status"] != "opt_in":
            result["status"] = "opt_in"
            result["matched_line"] = stripped
            result["reason"] = source_reason
            result["unattended"] = True
        if "full" in flags and result["escalation"] != "full":
            result["escalation"] = "full"
            result["escalation_matched_line"] = stripped
            result["escalation_reason"] = source_reason
        elif "stacked" in flags and result["escalation"] is None:
            result["escalation"] = "stacked"
            result["escalation_matched_line"] = stripped
            result["escalation_reason"] = source_reason

    if result["status"] != "opt_in":
        for line in lines_above_answers:
            if LEADING_UNATTENDED_RE.match(line):
                result["status"] = "near_miss"
                result["matched_line"] = line.strip()
                result["reason"] = "leading_unattended_above_answers"
                break

    if result["status"] == "none":
        for line in first_paragraph:
            if NEAR_MISS_VARIANT_RE.search(line):
                result["status"] = "near_miss"
                result["matched_line"] = line.strip()
                result["reason"] = "first_paragraph_variant"
                break

    return result
