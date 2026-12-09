"""Mechanical PR draft envelope parsing and unattended Draft check linting."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from paths import ControlPlaneError, SHA40_RE

GitRunner = Callable[[list[str], str | Path], subprocess.CompletedProcess[str]]

ALLOWED_DEFAULT_HEADINGS = frozenset({"Why", "What", "Design", "Tested"})
REQUIRED_DEFAULT_HEADINGS = frozenset({"Why", "What"})
PROCESS_VOCAB_RE = re.compile(
    r"assum|inferred|unverified|not (yet )?(verified|checked)|open question",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://\S+")
URL_EXTRACT_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
MAX_LINE_LENGTH = 160
DEFAULT_BULLET_CAP = 6
LARGE_DIFF_BULLET_CAP = 10
LARGE_DIFF_FILE_THRESHOLD = 10


def _default_git_runner(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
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


def _count_what_bullets(body: str) -> int:
    in_what = False
    count = 0
    for _, line in _iter_non_fenced_lines(body):
        match = HEADING_RE.match(line)
        if match:
            in_what = match.group(2).strip() == "What"
            continue
        if in_what and (line.startswith("- ") or line.startswith("* ")):
            count += 1
    return count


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


def _resolve_changed_file_count(
    changed_files: int | None,
    *,
    worktree: str | Path | None,
    base_sha: str | None,
    tip_sha: str | None,
    git_runner: GitRunner,
) -> int | None:
    if changed_files is not None:
        return changed_files
    if worktree is None or not base_sha or not tip_sha:
        return None
    base_rev = base_sha.strip()
    tip_rev = tip_sha.strip()
    if not base_rev or base_rev.startswith("-"):
        raise ValueError(f"Invalid base revision: {base_sha!r}")
    if not tip_rev or tip_rev.startswith("-"):
        raise ValueError(f"Invalid tip revision: {tip_sha!r}")
    res = git_runner(["diff", "--name-only", f"{base_rev}...{tip_rev}", "--"], worktree)
    if res.returncode != 0:
        err = res.stderr.strip() or res.stdout.strip() or "git diff --name-only failed"
        raise ControlPlaneError(f"Could not compute changed file count: {err}")
    return sum(1 for line in res.stdout.splitlines() if line.strip())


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
    git = git_runner or _default_git_runner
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
        body_headings = _extract_headings(body)
        if has_template:
            if body_headings != template_headings:
                failures.append(
                    f"Check 1 (Headings): body headings {body_headings} do not match template headings {template_headings}"
                )
        else:
            heading_set = set(body_headings)
            disallowed = sorted(heading_set - ALLOWED_DEFAULT_HEADINGS)
            missing = sorted(REQUIRED_DEFAULT_HEADINGS - heading_set)
            if disallowed:
                failures.append(
                    f"Check 1 (Headings): disallowed headings without template: {', '.join(disallowed)}"
                )
            if missing:
                failures.append(
                    f"Check 1 (Headings): missing required headings: {', '.join(missing)}"
                )

        # Check 2: Process vocabulary (skip verbatim template lines)
        for idx, line in enumerate(body.splitlines(), start=1):
            if line in template_lines:
                continue
            match = PROCESS_VOCAB_RE.search(line)
            if match:
                failures.append(
                    f"Check 2 (Process vocabulary): line {idx} matched {match.group(0)!r}"
                )

        # Check 3: Bounds (line length <= 160 unless URL; bullet cap without template)
        for idx, line in enumerate(body.splitlines(), start=1):
            if line in template_lines:
                continue
            if len(line) > MAX_LINE_LENGTH and not URL_RE.search(line):
                failures.append(
                    f"Check 3 (Bounds): line {idx} exceeds {MAX_LINE_LENGTH} chars ({len(line)}) without a URL"
                )

        if not has_template:
            effective_tip = tip_sha or approved_sha or parsed["branch_tip"]
            file_count = _resolve_changed_file_count(
                changed_files,
                worktree=worktree,
                base_sha=base_sha,
                tip_sha=effective_tip,
                git_runner=git,
            )
            cap = (
                LARGE_DIFF_BULLET_CAP
                if (file_count is not None and file_count > LARGE_DIFF_FILE_THRESHOLD)
                else DEFAULT_BULLET_CAP
            )
            bullet_count = _count_what_bullets(body)
            if bullet_count > cap:
                failures.append(
                    f"Check 3 (Bounds): ## What has {bullet_count} top-level bullets (cap {cap})"
                )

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
