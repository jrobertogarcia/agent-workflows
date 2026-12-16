#!/usr/bin/env python3
"""User-local Voice Bank helper for prose profiles (~/.agent-workflows/voice/<profile>.md)."""

from __future__ import annotations

import argparse
import datetime
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

PROFILES: frozenset[str] = frozenset(
    {"pr-handover", "review-comment", "plan-rfc", "repo-doc", "short-msg"}
)
VALID_SOURCES: frozenset[str] = frozenset({"calibration", "edit"})
DEFAULT_VOICE_DIR = Path.home() / ".agent-workflows" / "voice"
MAX_ENTRIES = 12
DEFAULT_SELECT_LIMIT = 3


class VoiceBankError(Exception):
    """Base error for Voice Bank operations."""


class InvalidProfileError(VoiceBankError):
    """Raised when a profile name is not in the allowlist or escapes the voice directory."""


class SecretDetectedError(VoiceBankError):
    """Raised when suspected credentials or secrets are detected in Voice Bank input."""


class MalformedVoiceBankError(VoiceBankError):
    """Raised when an existing Voice Bank file violates the expected Markdown schema."""


class InvalidContentError(VoiceBankError):
    """Raised when an entry's label, body, or edit content fails validation."""


@dataclass(frozen=True)
class VoiceEntry:
    kind: str  # "exemplar" | "edit"
    label: str
    saved: str  # ISO YYYY-MM-DD
    source: str  # "calibration" | "edit"
    text: str = ""
    before: str = ""
    after: str = ""


_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_ENTRY_HEADER_RE = re.compile(r"^## (Exemplar|Edit): (.+)$")
_META_COMMENT_RE = re.compile(
    r"^<!--\s*saved:\s*(\d{4}-\d{2}-\d{2})\s*\|\s*source:\s*(calibration|edit)\s*-->$"
)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private-key",
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    ),
    (
        "github-token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    (
        "api-key",
        re.compile(
            r"\b(?:"
            r"sk-ant-[A-Za-z0-9_-]{16,}"
            r"|sk-(?:proj-)?[A-Za-z0-9_-]{16,}"
            r"|(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"
            r"|AIza[0-9A-Za-z_-]{35}"
            r")\b"
        ),
    ),
    (
        "aws-key",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "slack-token",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    ),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    (
        "bearer-token",
        re.compile(
            r"\b(?:Authorization\s*:\s*(?:Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{8,}"
            r"|Bearer\s+[A-Za-z0-9._~+/=-]{16,})",
            re.IGNORECASE,
        ),
    ),
    (
        "credential-assignment",
        re.compile(
            r"\b(?:api[_-]?key|secret(?:[_-]?key)?|auth[_-]?token|access[_-]?token"
            r"|refresh[_-]?token|token|password|passwd|pwd|private[_-]?key"
            r"|client[_-]?secret|access[_-]?key)\s*[:=]\s*[\"']?[^\s\"'`]{6,}[\"']?",
            re.IGNORECASE,
        ),
    ),
    (
        "url-credentials",
        re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/@:]+:[^\s/@]+@[^\s/]+"),
    ),
)


def resolve_voice_path(profile: str, voice_dir: Path | None = None) -> Path:
    """Validate profile against the allowlist and resolve its Voice Bank path safely."""
    if profile not in PROFILES:
        valid = ", ".join(sorted(PROFILES))
        raise InvalidProfileError(f"Unsupported profile {profile!r}; expected one of: {valid}")
    base_dir = (voice_dir if voice_dir is not None else DEFAULT_VOICE_DIR).resolve()
    target = base_dir / f"{profile}.md"
    if not target.resolve().is_relative_to(base_dir):
        raise InvalidProfileError(f"Voice Bank path for {profile!r} escapes {base_dir}")
    return target


def detect_secret(text: str) -> str | None:
    """Return a safe secret category name if text contains a suspected credential, else None."""
    for category, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return category
    return None


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _strip_blank_edges(lines: list[str]) -> list[str]:
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _update_fence_state(line: str, fence: tuple[str, int] | None) -> tuple[str, int] | None:
    if fence is None:
        match = _FENCE_OPEN_RE.match(line)
        if match:
            marker = match.group(1)
            # Backtick info strings cannot contain backticks in CommonMark.
            if marker[0] != "`" or "`" not in match.group(2):
                return (marker[0], len(marker))
        return None
    fence_char, fence_len = fence
    stripped = line.lstrip(" ")
    if len(line) - len(stripped) <= 3 and stripped.rstrip() and set(stripped.rstrip()) == {fence_char}:
        if len(stripped.rstrip()) >= fence_len:
            return None
    return fence


def _has_entry_header_outside_fence(text: str) -> bool:
    fence: tuple[str, int] | None = None
    for line in _normalize_newlines(text).split("\n"):
        if fence is None and _ENTRY_HEADER_RE.match(line):
            return True
        fence = _update_fence_state(line, fence)
    return False


def _validate_date(value: str) -> str:
    if not _ISO_DATE_RE.match(value):
        raise ValueError(f"Invalid date {value!r}; expected YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date {value!r}; expected YYYY-MM-DD") from exc
    return value


def _validate_label(label: str) -> str:
    if "\n" in label or "\r" in label:
        raise InvalidContentError("Entry label must be a single line")
    cleaned = label.strip()
    if not cleaned:
        raise InvalidContentError("Entry label must not be empty")
    return cleaned


def _unquote_block(lines: list[str], start: int, section_name: str) -> tuple[str, int]:
    idx = start
    unquoted: list[str] = []
    while idx < len(lines) and lines[idx].startswith(">"):
        raw = lines[idx]
        if raw == ">":
            unquoted.append("")
        elif raw.startswith("> "):
            unquoted.append(raw[2:])
        else:
            unquoted.append(raw[1:])
        idx += 1
    if not unquoted:
        raise MalformedVoiceBankError(f"Edit entry {section_name} block is missing quoted lines")
    body = "\n".join(unquoted)
    if not body.strip():
        raise MalformedVoiceBankError(f"Edit entry {section_name} block must not be empty")
    return body, idx


def _parse_edit_body(lines: list[str]) -> tuple[str, str]:
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines) or lines[idx] != "Before:":
        raise MalformedVoiceBankError("Edit entry must start with 'Before:'")
    before, idx = _unquote_block(lines, idx + 1, "Before")

    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines) or lines[idx] != "After:":
        raise MalformedVoiceBankError("Edit entry must contain 'After:' block")
    after, idx = _unquote_block(lines, idx + 1, "After")

    for trailing in lines[idx:]:
        if trailing.strip():
            raise MalformedVoiceBankError(f"Unexpected trailing content in Edit entry: {trailing!r}")
    return before, after


def _parse_entry_block(kind_raw: str, label_raw: str, block_lines: list[str]) -> VoiceEntry:
    kind = kind_raw.lower()
    label = label_raw.strip()
    if not label:
        raise MalformedVoiceBankError(f"{kind_raw} entry has an empty label")

    idx = 0
    while idx < len(block_lines) and not block_lines[idx].strip():
        idx += 1
    if idx >= len(block_lines):
        raise MalformedVoiceBankError(f"{kind_raw} entry {label!r} is missing metadata comment")

    meta_match = _META_COMMENT_RE.match(block_lines[idx].strip())
    if not meta_match:
        raise MalformedVoiceBankError(
            f"{kind_raw} entry {label!r} has invalid metadata comment: {block_lines[idx]!r}"
        )
    saved_raw, source = meta_match.group(1), meta_match.group(2)
    try:
        saved = _validate_date(saved_raw)
    except ValueError as exc:
        raise MalformedVoiceBankError(str(exc)) from exc

    body_lines = block_lines[idx + 1 :]
    if kind == "exemplar":
        trimmed = _strip_blank_edges(body_lines)
        text = "\n".join(trimmed)
        if not text.strip():
            raise MalformedVoiceBankError(f"Exemplar entry {label!r} has an empty body")
        return VoiceEntry(kind="exemplar", label=label, saved=saved, source=source, text=text)

    if source != "edit":
        raise MalformedVoiceBankError(f"Edit entry {label!r} must have source 'edit', got {source!r}")
    before, after = _parse_edit_body(body_lines)
    return VoiceEntry(kind="edit", label=label, saved=saved, source=source, before=before, after=after)


def parse_voice_bank(content: str, expected_profile: str) -> list[VoiceEntry]:
    """Parse Voice Bank Markdown into VoiceEntry records, raising on schema corruption."""
    if expected_profile not in PROFILES:
        valid = ", ".join(sorted(PROFILES))
        raise InvalidProfileError(
            f"Unsupported profile {expected_profile!r}; expected one of: {valid}"
        )
    normalized = _normalize_newlines(content)
    if not normalized.strip():
        return []

    lines = normalized.split("\n")
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    expected_header = f"# Voice Bank: {expected_profile}"
    if lines[idx] != expected_header:
        raise MalformedVoiceBankError(
            f"Expected top-level header {expected_header!r}, found {lines[idx]!r}"
        )
    idx += 1

    blocks: list[tuple[str, str, list[str]]] = []
    current: tuple[str, str, list[str]] | None = None
    fence: tuple[str, int] | None = None

    for line in lines[idx:]:
        if fence is None:
            header_match = _ENTRY_HEADER_RE.match(line)
            if header_match:
                if current is not None:
                    blocks.append(current)
                current = (header_match.group(1), header_match.group(2), [])
                continue
        if current is None:
            if line.strip():
                raise MalformedVoiceBankError(
                    f"Unexpected content before first Voice Bank entry: {line!r}"
                )
            continue
        current[2].append(line)
        fence = _update_fence_state(line, fence)

    if current is not None:
        blocks.append(current)

    return [_parse_entry_block(kind, label, block_lines) for kind, label, block_lines in blocks]


def _quote_block(text: str) -> str:
    quoted: list[str] = []
    for line in _normalize_newlines(text).split("\n"):
        quoted.append(f"> {line}" if line else ">")
    return "\n".join(quoted)


def _render_entry(entry: VoiceEntry) -> str:
    meta = f"<!-- saved: {entry.saved} | source: {entry.source} -->"
    if entry.kind == "exemplar":
        return f"## Exemplar: {entry.label}\n{meta}\n\n{entry.text}"
    if entry.kind == "edit":
        return (
            f"## Edit: {entry.label}\n{meta}\n\n"
            f"Before:\n{_quote_block(entry.before)}\n\n"
            f"After:\n{_quote_block(entry.after)}"
        )
    raise ValueError(f"Unsupported VoiceEntry kind: {entry.kind!r}")


def render_voice_bank(profile: str, entries: list[VoiceEntry]) -> str:
    """Render a full Voice Bank Markdown document in canonical format."""
    if profile not in PROFILES:
        valid = ", ".join(sorted(PROFILES))
        raise InvalidProfileError(f"Unsupported profile {profile!r}; expected one of: {valid}")
    parts = [f"# Voice Bank: {profile}"]
    parts.extend(_render_entry(entry) for entry in entries)
    return "\n\n".join(parts) + "\n"


def render_selected_entries(entries: list[VoiceEntry]) -> str:
    """Render selected Voice Bank entries as Markdown for prompt injection."""
    if not entries:
        return ""
    return "\n\n".join(_render_entry(entry) for entry in entries) + "\n"


def load_entries(
    profile: str, voice_dir: Path | None = None, *, strict: bool = False
) -> list[VoiceEntry]:
    """Load entries for a profile. Silent fallback on read/schema errors when strict=False."""
    path = resolve_voice_path(profile, voice_dir)
    if not path.exists():
        return []
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        if strict:
            raise MalformedVoiceBankError(f"Cannot read Voice Bank file {path.name}: {exc}") from exc
        return []
    try:
        return parse_voice_bank(content, profile)
    except MalformedVoiceBankError:
        if strict:
            raise
        return []


def select_entries(
    profile: str, limit: int = DEFAULT_SELECT_LIMIT, voice_dir: Path | None = None
) -> list[VoiceEntry]:
    """Return up to `limit` most recent entries ordered newest-first."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    entries = load_entries(profile, voice_dir, strict=False)
    ranked = sorted(enumerate(entries), key=lambda pair: (pair[1].saved, pair[0]), reverse=True)
    return [entry for _, entry in ranked[:limit]]


def _prune_entries(entries: list[VoiceEntry], max_entries: int = MAX_ENTRIES) -> list[VoiceEntry]:
    ranked = sorted(enumerate(entries), key=lambda pair: (pair[1].saved, pair[0]), reverse=True)
    kept_indices = {idx for idx, _ in ranked[:max_entries]}
    kept = [(idx, entry) for idx, entry in enumerate(entries) if idx in kept_indices]
    kept.sort(key=lambda pair: (pair[1].saved, pair[0]))
    return [entry for _, entry in kept]


def _check_secrets(*texts: str) -> None:
    for text in texts:
        category = detect_secret(text)
        if category is not None:
            raise SecretDetectedError(
                f"Refusing to save Voice Bank entry: suspected secret detected ({category}). "
                "Scrub sensitive data and retry."
            )


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _clean_multiline(value: str, field_name: str) -> str:
    lines = _strip_blank_edges(_normalize_newlines(value).split("\n"))
    cleaned = "\n".join(lines)
    if not cleaned.strip():
        raise InvalidContentError(f"{field_name} must not be empty")
    return cleaned


def save_exemplar(
    profile: str,
    label: str,
    text: str,
    *,
    source: str = "calibration",
    saved: str | None = None,
    voice_dir: Path | None = None,
) -> Path:
    """Validate and atomically append an Exemplar entry, pruning to MAX_ENTRIES."""
    path = resolve_voice_path(profile, voice_dir)
    clean_label = _validate_label(label)
    if source not in VALID_SOURCES:
        raise ValueError(f"Unsupported source {source!r}; expected one of: {', '.join(sorted(VALID_SOURCES))}")
    saved_date = _validate_date(saved) if saved is not None else datetime.date.today().isoformat()
    clean_text = _clean_multiline(text, "Exemplar text")
    if _has_entry_header_outside_fence(clean_text):
        raise InvalidContentError(
            "Exemplar text must not contain bare '## Exemplar:' or '## Edit:' headings outside code fences"
        )
    _check_secrets(clean_label, clean_text)

    existing = load_entries(profile, voice_dir, strict=True)
    updated = _prune_entries(
        [
            *existing,
            VoiceEntry(
                kind="exemplar",
                label=clean_label,
                saved=saved_date,
                source=source,
                text=clean_text,
            ),
        ]
    )
    _write_text_atomic(path, render_voice_bank(profile, updated))
    return path


def save_edit(
    profile: str,
    label: str,
    before: str,
    after: str,
    *,
    saved: str | None = None,
    voice_dir: Path | None = None,
) -> Path:
    """Validate and atomically append an Edit entry, pruning to MAX_ENTRIES."""
    path = resolve_voice_path(profile, voice_dir)
    clean_label = _validate_label(label)
    saved_date = _validate_date(saved) if saved is not None else datetime.date.today().isoformat()
    clean_before = _clean_multiline(before, "Before text")
    clean_after = _clean_multiline(after, "After text")
    _check_secrets(clean_label, clean_before, clean_after)

    existing = load_entries(profile, voice_dir, strict=True)
    updated = _prune_entries(
        [
            *existing,
            VoiceEntry(
                kind="edit",
                label=clean_label,
                saved=saved_date,
                source="edit",
                before=clean_before,
                after=clean_after,
            ),
        ]
    )
    _write_text_atomic(path, render_voice_bank(profile, updated))
    return path


def _read_text_file(file_path: str) -> str:
    return Path(file_path).read_text(encoding="utf-8")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voice_bank.py",
        description="Read and update user-local Voice Bank Markdown files.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_select = sub.add_parser("select", help="Print up to N most recent entries for a profile.")
    p_select.add_argument("--profile", required=True, help="Target prose profile.")
    p_select.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SELECT_LIMIT,
        help=f"Maximum entries to return (default: {DEFAULT_SELECT_LIMIT}).",
    )
    p_select.add_argument("--voice-dir", type=Path, default=None, help="Override Voice Bank directory.")

    p_ex = sub.add_parser("save-exemplar", help="Save an Exemplar entry from a file or stdin.")
    p_ex.add_argument("--profile", required=True, help="Target prose profile.")
    p_ex.add_argument("--label", required=True, help="Single-line entry label.")
    p_ex.add_argument(
        "--source",
        default="calibration",
        choices=sorted(VALID_SOURCES),
        help="Origin of the exemplar (default: calibration).",
    )
    p_ex.add_argument("--date", default=None, help="ISO save date YYYY-MM-DD (default: today).")
    p_ex.add_argument("--voice-dir", type=Path, default=None, help="Override Voice Bank directory.")
    p_ex.add_argument("file", nargs="?", default="-", help="Input file path, or '-' for stdin.")

    p_edit = sub.add_parser("save-edit", help="Save a Before/After manual edit entry.")
    p_edit.add_argument("--profile", required=True, help="Target prose profile.")
    p_edit.add_argument("--label", required=True, help="Single-line entry label.")
    before_group = p_edit.add_mutually_exclusive_group(required=True)
    before_group.add_argument("--before", default=None, help="Original draft text.")
    before_group.add_argument("--before-file", default=None, help="Path to file with original draft text.")
    after_group = p_edit.add_mutually_exclusive_group(required=True)
    after_group.add_argument("--after", default=None, help="Edited draft text.")
    after_group.add_argument("--after-file", default=None, help="Path to file with edited draft text.")
    p_edit.add_argument("--date", default=None, help="ISO save date YYYY-MM-DD (default: today).")
    p_edit.add_argument("--voice-dir", type=Path, default=None, help="Override Voice Bank directory.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        if args.command == "select":
            entries = select_entries(args.profile, limit=args.limit, voice_dir=args.voice_dir)
            output = render_selected_entries(entries)
            if output:
                sys.stdout.write(output)
            return 0

        if args.command == "save-exemplar":
            text = sys.stdin.read() if args.file == "-" else _read_text_file(args.file)
            save_exemplar(
                args.profile,
                args.label,
                text,
                source=args.source,
                saved=args.date,
                voice_dir=args.voice_dir,
            )
            return 0

        if args.command == "save-edit":
            before = args.before if args.before is not None else _read_text_file(args.before_file)
            after = args.after if args.after is not None else _read_text_file(args.after_file)
            save_edit(
                args.profile,
                args.label,
                before,
                after,
                saved=args.date,
                voice_dir=args.voice_dir,
            )
            return 0
    except (SecretDetectedError, MalformedVoiceBankError, InvalidContentError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    except (InvalidProfileError, ValueError, OSError, UnicodeDecodeError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
