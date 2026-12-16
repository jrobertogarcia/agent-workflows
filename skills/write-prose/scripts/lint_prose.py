#!/usr/bin/env python3
"""Deterministic CLI linter for human-facing prose across artifact profiles."""

from __future__ import annotations

import argparse
import re
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProfileConfig:
    name: str
    max_sentence_words: int
    max_paragraph_sentences: int
    max_paragraph_words: int


@dataclass(frozen=True)
class Finding:
    line: int
    rule_id: str
    message: str

    def format(self, source: str) -> str:
        return f"{source}:{self.line}: [{self.rule_id}] {self.message}"


@dataclass(frozen=True)
class _ParsedLine:
    line_no: int
    kind: str  # code | blank | heading | hr | table | list_item | list_continuation | prose
    raw: str
    cleaned: str


@dataclass(frozen=True)
class _Sentence:
    start_line: int
    text: str
    word_count: int


PROFILES: dict[str, ProfileConfig] = {
    "pr-handover": ProfileConfig("pr-handover", 28, 4, 120),
    "short-msg": ProfileConfig("short-msg", 28, 4, 120),
    "review-comment": ProfileConfig("review-comment", 32, 4, 120),
    "plan-rfc": ProfileConfig("plan-rfc", 35, 5, 120),
    "repo-doc": ProfileConfig("repo-doc", 35, 5, 120),
}

_FENCE_OPEN_RE = re.compile(r"^\s*([`~]{3,})(.*)$")
_HEADING_RE = re.compile(r"^\s*#{1,6}(?:\s+|$)")
_HR_RE = re.compile(r"^\s*(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
_TABLE_RE = re.compile(r"^\s*\|.*\|\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")
_BLOCKQUOTE_RE = re.compile(r"^\s*(?:>\s*)+")

_MD_LINK_RE = re.compile(r"!?\[([^\]]{0,300})\]\(([^)\s]{1,500})(?:\s+\"[^\"]{0,200}\")?\)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>()\[\]]{1,500}")
_EMPHASIS_RE = re.compile(r"\*\*|__")

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_SENTENCE_END_RE = re.compile(r"[.!?]+(?:[\"'”’)\]]*)(?=\s|$)")

_ABBREVIATIONS = frozenset(
    {
        "dr.",
        "e.g.",
        "etc.",
        "fig.",
        "i.e.",
        "jr.",
        "mr.",
        "mrs.",
        "ms.",
        "no.",
        "prof.",
        "sr.",
        "st.",
        "vs.",
    }
)

_BINARY_CONTRAST_PATTERNS = (
    re.compile(r"\bnot\s+(?:just|only|merely|simply)\b[^.!?\n]{1,120}\bbut\b", re.IGNORECASE),
    re.compile(
        r"\b(?:it['’]s|it\s+is|this\s+is|that['’]s|that\s+is)\s+not\b"
        r"[^.!?\n]{1,80},\s*(?:it['’]s|it\s+is|this\s+is|that['’]s|that\s+is)\b",
        re.IGNORECASE,
    ),
)

_THROAT_CLEARING_RE = re.compile(
    r"^\s*(?:"
    r"in\s+this\s+(?:pr|pull\s+request|doc|document|guide|section|rfc|plan|commit)\b"
    r"|it\s+is\s+worth\s+noting\b"
    r"|it['’]s\s+worth\s+noting\b"
    r"|let['’]s\s+dive\s+in\b"
    r"|here\s+is\s+a\s+breakdown\b"
    r"|here['’]s\s+a\s+breakdown\b"
    r"|before\s+we\s+dive\s+in\b"
    r")",
    re.IGNORECASE,
)

_SUMMARY_RESTATEMENT_RE = re.compile(
    r"^\s*(?:"
    r"in\s+summary\s*,"
    r"|in\s+conclusion\s*,"
    r"|to\s+wrap\s+up\s*,"
    r"|ultimately\s*,"
    r"|all\s+in\s+all\s*,"
    r"|to\s+summarize\s*,"
    r")",
    re.IGNORECASE,
)

_TRIAD_RE = re.compile(r"\b([A-Za-z]+),\s+([A-Za-z]+),?\s+and\s+([A-Za-z]+)\b")

_ABSTRACT_BUZZWORDS = frozenset(
    {
        "accessible",
        "accurate",
        "actionable",
        "adaptable",
        "agile",
        "agility",
        "alignment",
        "clarity",
        "clean",
        "clear",
        "cohesive",
        "collaborative",
        "compelling",
        "comprehensive",
        "concise",
        "consistency",
        "consistent",
        "dependable",
        "durable",
        "dynamic",
        "effective",
        "efficiency",
        "efficient",
        "elegance",
        "elegant",
        "engaging",
        "extensible",
        "fast",
        "flexibility",
        "flexible",
        "focused",
        "holistic",
        "impactful",
        "inclusive",
        "innovation",
        "innovative",
        "insightful",
        "intuitive",
        "maintainability",
        "maintainable",
        "meaningful",
        "modern",
        "modular",
        "modularity",
        "performant",
        "performance",
        "polished",
        "portability",
        "portable",
        "powerful",
        "practical",
        "predictability",
        "predictable",
        "proactive",
        "productive",
        "quality",
        "readability",
        "readable",
        "reliability",
        "reliable",
        "resilience",
        "resilient",
        "responsive",
        "robust",
        "robustness",
        "scalability",
        "scalable",
        "seamless",
        "secure",
        "security",
        "simple",
        "simplicity",
        "stability",
        "streamlined",
        "structured",
        "sustainability",
        "sustainable",
        "transparency",
        "transparent",
        "trustworthy",
        "unified",
        "usability",
        "usable",
        "velocity",
        "versatile",
    }
)

_BOLD_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\*\*[^*\n]{1,120}\*\*\s*[:—–-]")

_LINE_SUFFIX_RE = re.compile(r":\d+(?:[-:]\d+)?$")
_COMMON_FILE_EXTENSIONS = frozenset(
    {
        ".c",
        ".cfg",
        ".cpp",
        ".css",
        ".csv",
        ".env",
        ".go",
        ".h",
        ".html",
        ".ini",
        ".java",
        ".jpg",
        ".js",
        ".json",
        ".jsx",
        ".lock",
        ".md",
        ".pdf",
        ".png",
        ".py",
        ".rb",
        ".rs",
        ".sh",
        ".sql",
        ".svg",
        ".toml",
        ".ts",
        ".tsx",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
    }
)


def _scan_inline_code(line: str) -> tuple[str, list[str]]:
    """Strip inline code spans (single or multi-backtick) and return (stripped, spans)."""
    out: list[str] = []
    spans: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if line[i] != "`":
            out.append(line[i])
            i += 1
            continue
        tick_start = i
        while i < n and line[i] == "`":
            i += 1
        tick_len = i - tick_start
        search = i
        close_pos = -1
        while search < n:
            idx = line.find("`", search)
            if idx == -1:
                break
            end = idx
            while end < n and line[end] == "`":
                end += 1
            if end - idx == tick_len:
                close_pos = idx
                break
            search = end
        if close_pos == -1:
            out.append(line[tick_start:i])
        else:
            spans.append(line[i:close_pos].strip())
            out.append(" ")
            i = close_pos + tick_len
    return "".join(out), spans


def _strip_bare_urls(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        url = match.group(0)
        trailing = ""
        while url and url[-1] in ".,!?;:":
            trailing = url[-1] + trailing
            url = url[:-1]
        return " " + trailing

    return _BARE_URL_RE.sub(_replace, text)


def _clean_line_for_prose(line: str) -> str:
    stripped, _ = _scan_inline_code(line)
    stripped = _MD_LINK_RE.sub(r"\1", stripped)
    stripped = _strip_bare_urls(stripped)
    stripped = _EMPHASIS_RE.sub("", stripped)
    return stripped


def _parse_lines(text: str) -> list[_ParsedLine]:
    parsed: list[_ParsedLine] = []
    fence_char = ""
    fence_len = 0

    for idx, raw in enumerate(text.splitlines(), start=1):
        if fence_char:
            stripped_ws = raw.strip()
            if (
                len(stripped_ws) >= fence_len
                and set(stripped_ws) == {fence_char}
            ):
                fence_char = ""
                fence_len = 0
            parsed.append(_ParsedLine(idx, "code", raw, ""))
            continue

        fence_match = _FENCE_OPEN_RE.match(raw)
        if fence_match:
            marker = fence_match.group(1)
            rest = fence_match.group(2)
            # CommonMark: backtick fence info strings cannot contain backticks.
            if not (marker[0] == "`" and "`" in rest):
                fence_char = marker[0]
                fence_len = len(marker)
                parsed.append(_ParsedLine(idx, "code", raw, ""))
                continue

        if not raw.strip():
            parsed.append(_ParsedLine(idx, "blank", raw, ""))
            continue
        if _HEADING_RE.match(raw):
            parsed.append(_ParsedLine(idx, "heading", raw, ""))
            continue
        if _HR_RE.match(raw):
            parsed.append(_ParsedLine(idx, "hr", raw, ""))
            continue
        if _TABLE_RE.match(raw):
            parsed.append(_ParsedLine(idx, "table", raw, ""))
            continue

        list_match = _LIST_ITEM_RE.match(raw)
        if list_match:
            body = raw[list_match.end() :]
            parsed.append(_ParsedLine(idx, "list_item", raw, _clean_line_for_prose(body)))
            continue

        unquoted = _BLOCKQUOTE_RE.sub("", raw)
        if not unquoted.strip():
            parsed.append(_ParsedLine(idx, "blank", raw, ""))
            continue
        if (
            parsed
            and parsed[-1].kind in ("list_item", "list_continuation")
            and raw[:1] in (" ", "\t")
        ):
            parsed.append(
                _ParsedLine(idx, "list_continuation", raw, _clean_line_for_prose(unquoted.lstrip()))
            )
            continue
        parsed.append(_ParsedLine(idx, "prose", raw, _clean_line_for_prose(unquoted)))

    return parsed


def _is_abbreviation_end(text: str, dot_end: int) -> bool:
    """Return True if the token ending at dot_end is a protected abbreviation."""
    token_start = dot_end
    while token_start > 0 and not text[token_start - 1].isspace():
        token_start -= 1
    token = text[token_start:dot_end].lstrip("\"'([“‘").lower()
    return token in _ABBREVIATIONS


def _line_for_offset(line_spans: list[tuple[int, int, int]], pos: int) -> int:
    for start, end, line_no in line_spans:
        if pos < end:
            return line_no
    return line_spans[-1][2]


def _build_sentence(
    joined: str,
    seg_start: int,
    seg_end: int,
    line_spans: list[tuple[int, int, int]],
) -> _Sentence | None:
    while seg_start < seg_end and joined[seg_start].isspace():
        seg_start += 1
    fragment = joined[seg_start:seg_end].strip()
    word_count = len(_WORD_RE.findall(fragment))
    if word_count == 0:
        return None
    return _Sentence(_line_for_offset(line_spans, seg_start), fragment, word_count)


def _segment_block(lines: list[_ParsedLine]) -> list[_Sentence]:
    """Segment a contiguous block of lines into sentences with 1-based start lines."""
    pieces: list[str] = []
    line_spans: list[tuple[int, int, int]] = []  # (start_offset, end_offset, line_no)
    offset = 0
    for idx, item in enumerate(lines):
        if idx > 0:
            pieces.append(" ")
            offset += 1
        start = offset
        pieces.append(item.cleaned)
        offset += len(item.cleaned)
        line_spans.append((start, offset, item.line_no))

    joined = "".join(pieces)
    sentences: list[_Sentence] = []
    seg_start = 0

    for match in _SENTENCE_END_RE.finditer(joined):
        end_pos = match.end()
        if joined[match.start()] == "." and _is_abbreviation_end(joined, match.start() + 1):
            continue
        sent = _build_sentence(joined, seg_start, end_pos, line_spans)
        if sent is not None:
            sentences.append(sent)
        seg_start = end_pos

    if seg_start < len(joined):
        sent = _build_sentence(joined, seg_start, len(joined), line_spans)
        if sent is not None:
            sentences.append(sent)

    return sentences


def _check_sentence_length(sentences: list[_Sentence], cfg: ProfileConfig) -> list[Finding]:
    return [
        Finding(
            sent.start_line,
            "sentence-length",
            f"Sentence has {sent.word_count} words (max {cfg.max_sentence_words} for {cfg.name}).",
        )
        for sent in sentences
        if sent.word_count > cfg.max_sentence_words
    ]


def _check_burstiness(sentences: list[_Sentence]) -> list[Finding]:
    if len(sentences) < 5:
        return []

    findings: list[Finding] = []
    lengths = [s.word_count for s in sentences]
    mean = statistics.mean(lengths)
    stdev = statistics.stdev(lengths)
    cv = stdev / mean if mean > 0 else 0.0

    if stdev < 3.0 or cv < 0.20:
        findings.append(
            Finding(
                sentences[0].start_line,
                "burstiness",
                f"Low sentence-length variance (stdev={stdev:.2f}, CV={cv:.2f}); vary sentence length.",
            )
        )

    i = 0
    n = len(lengths)
    while i + 4 <= n:
        window = lengths[i : i + 4]
        if max(window) - min(window) <= 4:
            end = i + 4
            while end < n and max(lengths[i : end + 1]) - min(lengths[i : end + 1]) <= 4:
                end += 1
            run = lengths[i:end]
            findings.append(
                Finding(
                    sentences[i].start_line,
                    "burstiness",
                    f"{end - i} consecutive sentences have similar length ({min(run)}-{max(run)} words); vary cadence.",
                )
            )
            i = end
        else:
            i += 1

    return findings


def _check_paragraph_cadence(
    paragraphs: list[tuple[int, list[_Sentence]]], cfg: ProfileConfig
) -> list[Finding]:
    findings: list[Finding] = []
    for start_line, para_sentences in paragraphs:
        sent_count = len(para_sentences)
        word_count = sum(s.word_count for s in para_sentences)
        if sent_count > cfg.max_paragraph_sentences or word_count > cfg.max_paragraph_words:
            findings.append(
                Finding(
                    start_line,
                    "paragraph-cadence",
                    f"Paragraph has {sent_count} sentences and {word_count} words "
                    f"(max {cfg.max_paragraph_sentences} sentences, {cfg.max_paragraph_words} words for {cfg.name}).",
                )
            )
    return findings


def _check_sentence_ai_tells(sentences: list[_Sentence]) -> list[Finding]:
    findings: list[Finding] = []
    for sent in sentences:
        if any(pat.search(sent.text) for pat in _BINARY_CONTRAST_PATTERNS):
            findings.append(
                Finding(
                    sent.start_line,
                    "ai-tell-binary-contrast",
                    "Avoid binary-contrast framing ('not just/only ... but ...' or 'it's not ..., it's ...').",
                )
            )
        if _THROAT_CLEARING_RE.search(sent.text):
            findings.append(
                Finding(
                    sent.start_line,
                    "ai-tell-throat-clearing",
                    "Remove throat-clearing opener and start directly with the point.",
                )
            )
        if _SUMMARY_RESTATEMENT_RE.search(sent.text):
            findings.append(
                Finding(
                    sent.start_line,
                    "ai-tell-summary-restatement",
                    "Remove summary restatement opener ('In summary,', 'In conclusion,', etc.).",
                )
            )
        for match in _TRIAD_RE.finditer(sent.text):
            words = tuple(w.lower() for w in match.groups())
            if all(w in _ABSTRACT_BUZZWORDS for w in words):
                findings.append(
                    Finding(
                        sent.start_line,
                        "ai-tell-rule-of-three",
                        f"Avoid abstract rule-of-three padding ('{match.group(0)}').",
                    )
                )
                break
    return findings


def _check_bold_bullet_wall(parsed_lines: list[_ParsedLine]) -> list[Finding]:
    findings: list[Finding] = []
    run_start = 0
    run_count = 0

    def _flush() -> None:
        nonlocal run_start, run_count
        if run_count >= 3:
            findings.append(
                Finding(
                    run_start,
                    "ai-tell-bold-bullet-wall",
                    f"Avoid bold-lead bullet wall ({run_count} consecutive bold-lead list items).",
                )
            )
        run_start = 0
        run_count = 0

    for item in parsed_lines:
        if item.kind in ("blank", "list_continuation"):
            continue
        if item.kind == "list_item" and _BOLD_BULLET_RE.match(item.raw):
            if run_count == 0:
                run_start = item.line_no
            run_count += 1
        else:
            _flush()
    _flush()
    return findings


def _normalize_repo_candidate(raw: str, *, require_path_shape: bool) -> str | None:
    cand = raw.strip()
    if not cand or any(ch.isspace() for ch in cand):
        return None
    if "://" in cand or cand.startswith(("mailto:", "#", "/", "~/", "-")):
        return None
    if any(ch in cand for ch in ("*", "?", "<", ">", "{", "}")):
        return None

    cand = cand.split("#", 1)[0]
    cand = _LINE_SUFFIX_RE.sub("", cand)
    if not cand:
        return None

    if require_path_shape:
        has_slash = "/" in cand
        has_known_ext = Path(cand).suffix.lower() in _COMMON_FILE_EXTENSIONS and not cand.startswith(".")
        if not (has_slash or has_known_ext):
            return None

    return cand


def _extract_repo_candidates(raw: str) -> list[str]:
    seen: set[str] = set()
    candidates: list[str] = []

    stripped_code, code_spans = _scan_inline_code(raw)
    for span in code_spans:
        cand = _normalize_repo_candidate(span, require_path_shape=True)
        if cand and cand not in seen:
            seen.add(cand)
            candidates.append(cand)

    for match in _MD_LINK_RE.finditer(stripped_code):
        cand = _normalize_repo_candidate(match.group(2), require_path_shape=False)
        if cand and cand not in seen:
            seen.add(cand)
            candidates.append(cand)

    return candidates


def _check_repo_paths(parsed_lines: list[_ParsedLine], repo: Path) -> list[Finding]:
    repo_root = repo.resolve()
    findings: list[Finding] = []

    for item in parsed_lines:
        if item.kind == "code":
            continue

        for cand in _extract_repo_candidates(item.raw):
            try:
                resolved = (repo_root / cand).resolve()
            except (OSError, ValueError):
                findings.append(
                    Finding(item.line_no, "missing-repo-path", f"Invalid repository path '{cand}'.")
                )
                continue
            if not resolved.is_relative_to(repo_root):
                findings.append(
                    Finding(
                        item.line_no,
                        "missing-repo-path",
                        f"Path '{cand}' escapes repository root.",
                    )
                )
            elif not resolved.exists():
                findings.append(
                    Finding(
                        item.line_no,
                        "missing-repo-path",
                        f"Path '{cand}' does not exist in repository.",
                    )
                )

    return findings


def lint_text(text: str, profile: str, repo: Path | None = None) -> list[Finding]:
    """Lint Markdown prose text against the selected profile and optional repo root."""
    if profile not in PROFILES:
        raise ValueError(f"Unknown profile: {profile!r}")
    cfg = PROFILES[profile]

    parsed_lines = _parse_lines(text)
    all_sentences: list[_Sentence] = []
    paragraphs: list[tuple[int, list[_Sentence]]] = []

    current_prose: list[_ParsedLine] = []
    current_list_item: list[_ParsedLine] = []

    def _flush_prose() -> None:
        if not current_prose:
            return
        para_sentences = _segment_block(current_prose)
        if para_sentences:
            paragraphs.append((current_prose[0].line_no, para_sentences))
            all_sentences.extend(para_sentences)
        current_prose.clear()

    def _flush_list_item() -> None:
        if not current_list_item:
            return
        all_sentences.extend(_segment_block(current_list_item))
        current_list_item.clear()

    for item in parsed_lines:
        if item.kind == "prose":
            _flush_list_item()
            current_prose.append(item)
        elif item.kind == "list_item":
            _flush_prose()
            _flush_list_item()
            current_list_item.append(item)
        elif item.kind == "list_continuation":
            current_list_item.append(item)
        else:
            _flush_prose()
            _flush_list_item()
    _flush_prose()
    _flush_list_item()

    findings: list[Finding] = []
    findings.extend(_check_sentence_length(all_sentences, cfg))
    findings.extend(_check_burstiness(all_sentences))
    findings.extend(_check_paragraph_cadence(paragraphs, cfg))
    findings.extend(_check_sentence_ai_tells(all_sentences))
    findings.extend(_check_bold_bullet_wall(parsed_lines))
    if repo is not None:
        findings.extend(_check_repo_paths(parsed_lines, repo))

    findings.sort(key=lambda f: (f.line, f.rule_id, f.message))
    return findings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic prose linter for human-facing artifacts."
    )
    parser.add_argument(
        "--profile",
        required=True,
        choices=sorted(PROFILES),
        help="Artifact prose profile to enforce.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Optional repository root for validating relative file paths.",
    )
    parser.add_argument(
        "file",
        nargs="?",
        default=None,
        help="Markdown file to lint (omit or pass '-' to read stdin).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.repo is not None and not args.repo.is_dir():
        print(f"error: --repo is not an existing directory: {args.repo}", file=sys.stderr)
        return 2

    if args.file is None or args.file == "-":
        source = "<stdin>"
        try:
            text = sys.stdin.read()
        except (OSError, UnicodeDecodeError) as exc:
            print(f"error: failed reading stdin: {exc}", file=sys.stderr)
            return 2
    else:
        source = args.file
        try:
            text = Path(args.file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"error: failed reading '{args.file}': {exc}", file=sys.stderr)
            return 2

    findings = lint_text(text, args.profile, repo=args.repo)
    for finding in findings:
        print(finding.format(source))
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
