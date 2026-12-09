"""Opt-in and word-boundary near-miss detection for unattended orchestrate runs."""

from __future__ import annotations

import re
from typing import Any

OPT_IN_COMMAND_RE = re.compile(
    r"^\s*(?:[/\$]|[^\s:]+:)orchestrate\s+unattended\b",
    re.IGNORECASE,
)
ANSWERS_HEADING_RE = re.compile(r"^\s*##\s+Answers\s*$", re.IGNORECASE)
LEADING_UNATTENDED_RE = re.compile(r"^\s*unattended\b", re.IGNORECASE)
NEAR_MISS_VARIANT_RE = re.compile(
    r"\b(?:un-?at[a-z-]*|unnat[a-z-]*|un\s+attend[a-z-]*|non-?attended|not\s+attended)\b",
    re.IGNORECASE,
)


def detect_unattended(text: str) -> dict[str, Any]:
    """Classify input text as unattended opt_in, near_miss, or none."""
    if not isinstance(text, str) or not text.strip():
        return {"status": "none", "matched_line": None, "reason": None}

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
        return {"status": "none", "matched_line": None, "reason": None}

    first_line = first_paragraph[0]
    if OPT_IN_COMMAND_RE.match(first_line):
        return {
            "status": "opt_in",
            "matched_line": first_line.strip(),
            "reason": "command_opt_in",
        }

    for line in first_paragraph:
        if line.strip().lower() == "unattended":
            return {
                "status": "opt_in",
                "matched_line": line.strip(),
                "reason": "standalone_first_paragraph",
            }

    for line in lines_above_answers:
        if LEADING_UNATTENDED_RE.match(line):
            return {
                "status": "near_miss",
                "matched_line": line.strip(),
                "reason": "leading_unattended_above_answers",
            }

    for line in first_paragraph:
        if NEAR_MISS_VARIANT_RE.search(line):
            return {
                "status": "near_miss",
                "matched_line": line.strip(),
                "reason": "first_paragraph_variant",
            }

    return {"status": "none", "matched_line": None, "reason": None}
