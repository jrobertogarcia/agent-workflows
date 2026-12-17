"""Mechanical PR draft envelope parsing and unattended Draft check linting."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from paths import SHA40_RE

GitRunner = Callable[[list[str], str | Path], subprocess.CompletedProcess[str]]

PROCESS_VOCAB_RE = re.compile(
    r"assum|inferred|unverified|not (yet )?(verified|checked)|open question",
    re.IGNORECASE,
)
URL_EXTRACT_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
MAX_BULLET_LIST_ITEMS = 12
TOP_LEVEL_BULLET_RE = re.compile(r"^[-*+]\s+")
PLACEHOLDER_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:n/a|tbd|todo)\s*[.:!?]*\s*$",
    re.IGNORECASE,
)


def parse_pr_draft(text: str) -> dict[str, Any]:
    """Parse pr-draft.md envelope and return structured fields plus envelope errors."""
    lines = text.splitlines()
    errors: list[str] = []
    branch_tip: str | None = None
    missing_links: str | None = None
    title: str | None = None
    body = ""

    if len(lines) < 5:
        errors.append("pr-draft.md must have at least 5 lines (3 header lines, blank line, body)")

    if len(lines) >= 1:
        line1 = lines[0]
        if line1.startswith("Branch tip: "):
            candidate = line1[len("Branch tip: ") :].strip()
            if SHA40_RE.match(candidate):
                branch_tip = candidate
            else:
                errors.append(f"Line 1 'Branch tip:' must be a 40-hex SHA, got {candidate!r}")
        else:
            errors.append("Line 1 must start with 'Branch tip: <40-hex-sha>'")

    if len(lines) >= 2:
        line2 = lines[1]
        if line2.startswith("Missing links: "):
            val = line2[len("Missing links: ") :].strip()
            if val:
                missing_links = val
            else:
                errors.append("Line 2 'Missing links:' must be non-empty")
        else:
            errors.append("Line 2 must start with 'Missing links: '")

    if len(lines) >= 3:
        line3 = lines[2]
        if line3.startswith("Title: "):
            val = line3[len("Title: ") :].strip()
            if val:
                title = val
            else:
                errors.append("Line 3 'Title:' must be non-empty")
        else:
            errors.append("Line 3 must start with 'Title: '")

    if len(lines) >= 4 and lines[3] != "":
        errors.append("Line 4 must be a blank line separating headers from body")

    if len(lines) >= 5:
        body = "\n".join(lines[4:])
        if not body.strip():
            errors.append("Body (lines 5+) must be non-empty")

    return {
        "envelope_ok": not errors,
        "envelope_errors": errors,
        "branch_tip": branch_tip,
        "missing_links": missing_links,
        "title": title,
        "body": body,
    }


def _iter_non_fenced_lines(text: str) -> list[tuple[int, str]]:
    """Return (1-based line number, line) pairs outside markdown fenced code blocks."""
    out: list[tuple[int, str]] = []
    fence_char: str | None = None
    fence_len = 0
    for idx, line in enumerate(text.splitlines(), start=1):
        match = FENCE_RE.match(line)
        if fence_char is None:
            if match:
                fence_char = match.group(1)[0]
                fence_len = len(match.group(1))
                continue
            out.append((idx, line))
        else:
            stripped = line.strip()
            if (
                stripped
                and set(stripped) == {fence_char}
                and len(stripped) >= fence_len
            ):
                fence_char = None
                fence_len = 0
    return out


def _extract_headings(text: str) -> list[str]:
    headings: list[str] = []
    for _, line in _iter_non_fenced_lines(text):
        match = HEADING_RE.match(line)
        if match:
            headings.append(match.group(2).strip())
    return headings


def _check_untemplated_headings(body: str) -> list[str]:
    failures: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    current_heading: tuple[int, str] | None = None
    non_blank_count = 0
    has_real_content = False

    def finalize_section() -> None:
        if current_heading is None:
            return
        heading_line, heading_text = current_heading
        if non_blank_count == 0:
            failures.append(
                f"Check 1 (Headings): empty section '{heading_text}' at line {heading_line}"
            )
        elif not has_real_content:
            failures.append(
                f"Check 1 (Headings): placeholder-only section '{heading_text}' at line {heading_line}"
            )

    for idx, line in enumerate(body.splitlines(), start=1):
        if fence_char is not None:
            stripped = line.strip()
            if (
                stripped
                and set(stripped) == {fence_char}
                and len(stripped) >= fence_len
            ):
                fence_char = None
                fence_len = 0
            elif current_heading is not None and stripped:
                non_blank_count += 1
                has_real_content = True
            continue

        fence_match = FENCE_RE.match(line)
        if fence_match:
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            continue

        heading_match = HEADING_RE.match(line)
        if heading_match:
            finalize_section()
            level = len(heading_match.group(1))
            heading_text = heading_match.group(2).strip()
            if level == 1:
                failures.append(
                    f"Check 1 (Headings): line {idx} uses H1 heading; use ## or ### instead"
                )
            current_heading = (idx, heading_text)
            non_blank_count = 0
            has_real_content = False
        elif current_heading is not None and line.strip():
            non_blank_count += 1
            if not PLACEHOLDER_LINE_RE.match(line):
                has_real_content = True

    finalize_section()
    return failures


def _check_bullet_list_bounds(body: str, template_lines: set[str]) -> list[str]:
    failures: list[str] = []
    current_count = 0
    start_line = 0

    def flush() -> None:
        nonlocal current_count, start_line
        if current_count > MAX_BULLET_LIST_ITEMS:
            failures.append(
                f"Check 3 (Bounds): top-level bullet list starting at line {start_line} has {current_count} items (cap {MAX_BULLET_LIST_ITEMS})"
            )
        current_count = 0
        start_line = 0

    for idx, line in _iter_non_fenced_lines(body):
        if line in template_lines:
            if HEADING_RE.match(line):
                flush()
            continue
        if TOP_LEVEL_BULLET_RE.match(line):
            current_count += 1
            if current_count == 1:
                start_line = idx
        elif line.strip() == "" or line.startswith((" ", "\t")):
            continue
        else:
            flush()

    flush()
    return failures


def _extract_handover_links(handover_text: str) -> list[str]:
    in_links = False
    urls: list[str] = []
    seen: set[str] = set()
    for _, line in _iter_non_fenced_lines(handover_text):
        match = HEADING_RE.match(line)
        if match:
            in_links = match.group(2).strip().lower() == "links"
            continue
        if in_links:
            for raw_url in URL_EXTRACT_RE.findall(line):
                cleaned = raw_url.rstrip(".,;:")
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    urls.append(cleaned)
    return urls


def lint_pr_draft(
    draft_text: str,
    *,
    approved_sha: str | None = None,
    check_body: bool = True,
    template_path: str | Path | None = None,
    handover_path: str | Path | None = None,
    parent_pr_url: str | None = None,
    changed_files: int | None = None,
    worktree: str | Path | None = None,
    base_sha: str | None = None,
    tip_sha: str | None = None,
    git_runner: GitRunner | None = None,
) -> dict[str, Any]:
    """Validate pr-draft.md envelope and (when check_body=True) mechanical Draft checks."""
    del changed_files, worktree, base_sha, tip_sha, git_runner
    parsed = parse_pr_draft(draft_text)
    failures: list[str] = list(parsed["envelope_errors"])
    envelope_ok = parsed["envelope_ok"]

    if approved_sha is not None and parsed["branch_tip"] is not None:
        if parsed["branch_tip"] != approved_sha:
            envelope_ok = False
            failures.append(
                f"Branch tip mismatch: draft has {parsed['branch_tip']}, expected {approved_sha}"
            )
    elif approved_sha is not None and parsed["branch_tip"] is None:
        envelope_ok = False

    if check_body:
        body = parsed["body"]
        has_template = (
            template_path is not None
            and str(template_path).strip() != ""
            and str(template_path).strip().lower() != "none"
        )
        template_lines: set[str] = set()
        template_headings: list[str] = []
        if has_template:
            t_path = Path(template_path)  # type: ignore[arg-type]
            if not t_path.is_file():
                raise FileNotFoundError(f"PR template not found: {t_path}")
            t_text = t_path.read_text(encoding="utf-8")
            template_lines = set(t_text.splitlines())
            template_headings = _extract_headings(t_text)

        # Check 1: Headings
        if has_template:
            body_headings = _extract_headings(body)
            if body_headings != template_headings:
                failures.append(
                    f"Check 1 (Headings): body headings {body_headings} do not match template headings {template_headings}"
                )
        else:
            failures.extend(_check_untemplated_headings(body))

        # Check 2: Process vocabulary (skip verbatim template lines)
        for idx, line in enumerate(body.splitlines(), start=1):
            if line in template_lines:
                continue
            match = PROCESS_VOCAB_RE.search(line)
            if match:
                failures.append(
                    f"Check 2 (Process vocabulary): line {idx} matched {match.group(0)!r}"
                )

        # Check 3: Bounds (at most 12 top-level items per bullet list; skip verbatim template lines)
        failures.extend(_check_bullet_list_bounds(body, template_lines))

        # Check 4: Links
        required_urls: list[str] = []
        if handover_path is not None and str(handover_path).strip():
            h_path = Path(handover_path)
            if not h_path.is_file():
                raise FileNotFoundError(f"Handover file not found: {h_path}")
            required_urls.extend(_extract_handover_links(h_path.read_text(encoding="utf-8")))
        if parent_pr_url and parent_pr_url.strip():
            url = parent_pr_url.strip()
            if url not in required_urls:
                required_urls.append(url)
        for url in required_urls:
            if url not in body:
                failures.append(f"Check 4 (Links): required URL missing from body: {url}")

    return {
        "status": "PASS" if not failures else "FAIL",
        "passed": not failures,
        "envelope_ok": envelope_ok,
        "failures": failures,
        "branch_tip": parsed["branch_tip"],
        "missing_links": parsed["missing_links"],
        "title": parsed["title"],
    }
