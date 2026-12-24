"""Strict SKILL.md frontmatter parser: accepts only a subset that every YAML parser reads the same way."""

from __future__ import annotations

import json
import re

_LINE_RE = re.compile(r"([A-Za-z][A-Za-z0-9_-]*): (.+)")
_LEADING_INDICATORS = "-?:,[]{}#&*!|>'\"%@`"


def _parse_value(raw: str) -> str:
    if raw.startswith('"'):
        return json.loads(raw)
    if (
        raw[0] in _LEADING_INDICATORS
        or raw != raw.strip()
        or not raw.isprintable()
        or ": " in raw
        or " #" in raw
        or raw.endswith(":")
    ):
        raise ValueError("plain value is not safe YAML; double-quote it")
    return raw


def parse_skill(text: str) -> tuple[dict[str, str], str]:
    """Return a SKILL.md's (metadata, body); raise ValueError on anything outside the accepted subset."""
    lines = text.split("\n")
    if lines[0] != "---":
        raise ValueError("missing opening ---")
    if "---" not in lines[1:]:
        raise ValueError("missing closing ---")
    end = lines.index("---", 1)

    metadata: dict[str, str] = {}
    for number, line in enumerate(lines[1:end], start=2):
        match = _LINE_RE.fullmatch(line)
        if match is None:
            raise ValueError(f"line {number}: expected `key: value`")
        key, raw = match.groups()
        if key in metadata:
            raise ValueError(f"line {number}: duplicate key {key!r}")
        try:
            metadata[key] = _parse_value(raw)
        except ValueError as err:
            raise ValueError(f"line {number}: {err}") from err
    return metadata, "\n".join(lines[end + 1 :])
