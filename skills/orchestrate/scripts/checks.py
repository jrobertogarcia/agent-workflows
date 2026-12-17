"""Deterministic worker-output parsing, post-step verification, and handover updates."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from boot import (
    GitRunner,
    _check_branch_anchor,
    _check_clean_worktree,
    _default_git_runner,
)
from paths import ControlPlaneError, SHA40_RE, atomic_write_text

STEP_TOKENS: dict[str, tuple[str, ...]] = {
    "story": ("READY",),
    "decompose": ("READY",),
    "plan": ("READY",),
    "resolve": ("SETTLED", "NEEDS-DECISION"),
    "A1": ("DONE", "FAIL-IN-SCOPE", "FAIL-UNRELATED"),
    "A1-fix": ("DONE", "FAIL-IN-SCOPE", "FAIL-UNRELATED"),
    "A1f": ("DONE", "FAIL-IN-SCOPE", "FAIL-UNRELATED"),
    "A1-verify": ("DONE", "FAIL-IN-SCOPE", "FAIL-UNRELATED"),
    "B": ("APPROVE", "REQUEST CHANGES"),
    "draft": ("DONE",),
    "replies": ("DONE",),
    "upper-check": ("PASS", "FAIL-IN-SCOPE", "FAIL-UNRELATED"),
    "inventory": ("READY",),
    "tickets": ("DONE",),
}

COMMITTING_STEPS: frozenset[str] = frozenset({"A1", "A1-fix", "A1f", "A1-verify"})
RETIRED_STEPS: frozenset[str] = frozenset({"context", "A2", "A2f"})
VALID_ESCALATIONS: frozenset[str] = frozenset({"none", "multi-pr", "high-ambiguity"})

_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_NOT_RUN_RE = re.compile(r"^Not run:\s*(.+)$")
_NOT_RUN_NONE = frozenset({"none", "n/a", "-", "none."})

_RESULT_RE = re.compile(r"^Result:\s*(.+)$")
_REPORT_RE = re.compile(r"^Report:\s*(.+)$")
_SUMMARY_RE = re.compile(r"^Summary:\s*(.+)$")
_BRANCH_RE = re.compile(r"^Branch:\s*(.+)$")
_SCOPE_RE = re.compile(r"^Scope:\s*(.*)$")
_ESCALATION_RE = re.compile(r"^Escalation:\s*(.+)$")
_FINDING_RE = re.compile(
    r"^Finding\s+(\d+):\s+(Critical|Important|Suggestion|Nitpick)\s+(New|carried)$"
)
_ITEM_B_RE = re.compile(
    r"^Item\s+(\d+):\s+(fix|defer|discuss)\s+Tier:\s+(small|large)\s+(settled|needs-you)$"
)
_ITEM_TRIAGE_RE = re.compile(
    r"^Item\s+(\d+):\s+(fix|defer|discuss|already answered)\s+Tier:\s+(small|large)\s+(settled|needs-you)$"
)
_TICKET_RE = re.compile(r"^C(\d+):\s+(written|mismatch|skipped|draft)\s+(\S+)$")

_HEADING_RE = re.compile(r"^#{1,6}\s+")
_VERIF_HEADING_RE = re.compile(r"^#{1,6}\s+.*\b(verification|tested|checks)\b", re.IGNORECASE)
_NONE_DEFINED_RE = re.compile(
    r"\b(no checks defined|none defined|no repo checks|no automated checks)\b",
    re.IGNORECASE,
)
_NON_BLOCKING_HEADING_RE = re.compile(r"^##\s+Non-blocking review notes\s*$")
_H2_RE = re.compile(r"^##\s+")
_FINDINGS_SECTION_RE = re.compile(
    r"^##\s+(?:Review\s+)?(?:Findings|Issues|Review\s+Feedback)\b",
    re.IGNORECASE,
)
_FINDING_BODY_HEADING_RE = re.compile(
    r"^#{2,6}\s+(Finding\s+)?(\d+)[\).:\-\s]+(.+)$"
)
_FINDING_BODY_LIST_RE = re.compile(
    r"^(?:[-*]\s+)?(?:\*\*)?(Finding\s+)?(\d+)[\).:\]]\s*(.+)$"
)


def _merge_unique(*lists: list[str]) -> list[str]:
    return list(dict.fromkeys(item for items in lists for item in items))


def iter_non_fenced_lines(text: str) -> list[tuple[int, str]]:
    """Return 1-based (line_number, line) tuples excluding fenced code blocks."""
    result: list[tuple[int, str]] = []
    fence_char: str | None = None
    fence_len = 0

    for lineno, line in enumerate(text.splitlines(), start=1):
        if fence_char is None:
            m = _FENCE_OPEN_RE.match(line)
            if m:
                marker = m.group(1)
                fence_char = marker[0]
                fence_len = len(marker)
                continue
            result.append((lineno, line))
        else:
            stripped = line.strip()
            if (
                len(stripped) >= fence_len
                and set(stripped) == {fence_char}
            ):
                fence_char = None
                fence_len = 0
    return result


def extract_not_run(text: str) -> list[str]:
    """Extract non-placeholder `Not run: ...` entries outside fenced blocks."""
    entries: list[str] = []
    for _, line in iter_non_fenced_lines(text):
        m = _NOT_RUN_RE.match(line.strip())
        if not m:
            continue
        val = m.group(1).strip()
        if val.lower() in _NOT_RUN_NONE:
            continue
        if val not in entries:
            entries.append(val)
    return entries


def _parse_int_field(lines: list[str], label: str) -> int | None:
    pattern = re.compile(rf"^{re.escape(label)}:\s*(.+)$")
    matched: str | None = None
    for line in lines:
        m = pattern.match(line)
        if m:
            matched = m.group(1).strip()
    if matched is None or not matched.isdigit():
        return None
    return int(matched)


def _parse_findings(lines: list[str]) -> dict[int, dict[str, Any]]:
    """Parse `Finding <n>: <Severity> <New|carried>` taking the first match per <n>."""
    findings: dict[int, dict[str, Any]] = {}
    for line in lines:
        m = _FINDING_RE.match(line)
        if not m:
            continue
        num = int(m.group(1))
        if num not in findings:
            findings[num] = {
                "number": num,
                "severity": m.group(2),
                "status": m.group(3),
            }
    return findings


def _parse_items(lines: list[str], *, allow_already_answered: bool) -> dict[int, dict[str, Any]]:
    """Parse `Item <n>: ...` taking the last match per <n>."""
    pattern = _ITEM_TRIAGE_RE if allow_already_answered else _ITEM_B_RE
    items: dict[int, dict[str, Any]] = {}
    for line in lines:
        m = pattern.match(line)
        if not m:
            continue
        num = int(m.group(1))
        items[num] = {
            "number": num,
            "action": m.group(2),
            "tier": m.group(3),
            "resolution": m.group(4),
        }
    return items


def _extract_decompose_layers(report_text: str) -> list[dict[str, str]]:
    layers: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for _, raw in iter_non_fenced_lines(report_text):
        line = raw.strip()
        m_br = _BRANCH_RE.match(line)
        if m_br:
            current = {"branch": m_br.group(1).strip(), "scope": ""}
            layers.append(current)
            continue
        m_sc = _SCOPE_RE.match(line)
        if m_sc and current is not None and not current["scope"]:
            current["scope"] = m_sc.group(1).strip()
    return layers


def validate_step_id(step_id: str) -> None:
    """Raise ValueError if step_id is retired or unknown."""
    if step_id in RETIRED_STEPS:
        raise ValueError(f"Retired step_id is not supported: {step_id!r}")
    if step_id not in STEP_TOKENS:
        raise ValueError(f"Unknown step_id: {step_id!r}")


def _transient(step_id: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "stopped": False, "transient": True, "step_id": step_id, "reason": reason, **extra}


def _validate_step_fields(
    step_id: str,
    token: str,
    lines: list[str],
    reply_text: str,
    report_text: str | None,
    *,
    purpose: str | None,
    fix_diff: bool,
    pre_branch: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Validate step-specific closing lines; return (transient_error, extra_fields)."""
    extra: dict[str, Any] = {}

    if step_id in ("story", "inventory"):
        open_items = _parse_int_field(lines, "Open items")
        if open_items is None:
            return _transient(step_id, "invalid_open_items"), extra
        extra["open_items"] = open_items

    elif step_id == "decompose":
        layers_count = _parse_int_field(lines, "Layers")
        if layers_count is None or layers_count < 1:
            return _transient(step_id, "invalid_layers"), extra
        extra["layers_count"] = layers_count
        if report_text is not None:
            layers = _extract_decompose_layers(report_text)
            if len(layers) != layers_count or any(
                not lyr["branch"] or not lyr["scope"] for lyr in layers
            ):
                return (
                    _transient(
                        step_id,
                        "invalid_decompose_layers",
                        expected_layers=layers_count,
                        parsed_layers=len(layers),
                    ),
                    extra,
                )
            extra["layers"] = layers

    elif step_id == "plan":
        open_items = _parse_int_field(lines, "Open items")
        if open_items is None:
            return _transient(step_id, "invalid_open_items"), extra
        escalation: str | None = None
        branch: str | None = None
        for line in lines:
            m_esc = _ESCALATION_RE.match(line)
            if m_esc:
                escalation = m_esc.group(1).strip()
            m_br = _BRANCH_RE.match(line)
            if m_br:
                branch = m_br.group(1).strip()
        if escalation not in VALID_ESCALATIONS:
            return _transient(step_id, "invalid_escalation", raw_escalation=escalation), extra
        if pre_branch and escalation == "none" and not branch:
            return _transient(step_id, "missing_branch"), extra
        extra.update(open_items=open_items, escalation=escalation, branch=branch)

    elif step_id == "resolve":
        if purpose == "plan":
            plan_changes = _parse_int_field(lines, "Plan changes")
            if plan_changes is None:
                return _transient(step_id, "invalid_plan_changes"), extra
            extra["plan_changes"] = plan_changes
        elif purpose == "close-out":
            inv_changes = _parse_int_field(lines, "Inventory changes")
            if inv_changes is None:
                return _transient(step_id, "invalid_inventory_changes"), extra
            extra["inventory_changes"] = inv_changes
        elif purpose == "triage":
            extra["items"] = _parse_items(lines, allow_already_answered=True)

    elif step_id in COMMITTING_STEPS or step_id == "upper-check":
        reply_nr = extract_not_run(reply_text)
        report_nr = extract_not_run(report_text) if report_text is not None else []
        extra["not_run"] = _merge_unique(reply_nr, report_nr)

    elif step_id == "B":
        open_items = _parse_int_field(lines, "Open items")
        if open_items is None:
            return _transient(step_id, "invalid_open_items"), extra
        findings = _parse_findings(lines)
        items = _parse_items(lines, allow_already_answered=False)
        if fix_diff:
            new_blocking = _parse_int_field(lines, "New blocking")
            if new_blocking is None:
                return _transient(step_id, "invalid_new_blocking"), extra
            extra["new_blocking"] = new_blocking
        if token == "REQUEST CHANGES" and not any(
            f["severity"] in ("Critical", "Important") for f in findings.values()
        ):
            return _transient(step_id, "request_changes_without_blocking_finding"), extra
        extra.update(open_items=open_items, findings=findings, items=items)

    elif step_id == "tickets":
        tickets: dict[int, dict[str, str]] = {}
        for line in lines:
            m_tk = _TICKET_RE.match(line)
            if m_tk:
                tickets[int(m_tk.group(1))] = {"status": m_tk.group(2), "url": m_tk.group(3)}
        extra["tickets"] = tickets

    return None, extra


def parse_worker_reply(
    step_id: str,
    reply_text: str,
    *,
    report_path: str | Path | None = None,
    purpose: str | None = None,
    fix_diff: bool = False,
    pre_branch: bool = False,
) -> dict[str, Any]:
    """Parse and validate worker closing lines and step-specific contracts."""
    validate_step_id(step_id)

    report_text: str | None = None
    if report_path is not None:
        rp = Path(report_path)
        if not rp.is_file():
            return _transient(step_id, "missing_report", report_path=str(rp))
        report_text = rp.read_text(encoding="utf-8")
        if not report_text.strip():
            return _transient(step_id, "missing_report", report_path=str(rp))

    lines = [line.strip() for _, line in iter_non_fenced_lines(reply_text) if line.strip()]
    if not lines:
        return _transient(step_id, "missing_or_invalid_result")

    last_line = lines[-1]
    m_res = _RESULT_RE.match(last_line)
    if not m_res:
        return _transient(step_id, "missing_or_invalid_result", raw_result=last_line)
    token = m_res.group(1).strip()
    if token != "STOPPED" and token not in STEP_TOKENS[step_id]:
        return _transient(step_id, "missing_or_invalid_result", raw_result=last_line)

    parsed_report: str | None = None
    parsed_summary: str | None = None
    for line in lines:
        m_rep = _REPORT_RE.match(line)
        if m_rep:
            parsed_report = m_rep.group(1).strip()
        m_sum = _SUMMARY_RE.match(line)
        if m_sum:
            parsed_summary = m_sum.group(1).strip()

    if token == "STOPPED":
        return {
            "ok": True,
            "stopped": True,
            "transient": False,
            "step_id": step_id,
            "result": "STOPPED",
            "report": parsed_report,
            "summary": parsed_summary,
        }

    err, extra = _validate_step_fields(
        step_id,
        token,
        lines,
        reply_text,
        report_text,
        purpose=purpose,
        fix_diff=fix_diff,
        pre_branch=pre_branch,
    )
    if err is not None:
        return err

    return {
        "ok": True,
        "stopped": False,
        "transient": False,
        "step_id": step_id,
        "result": token,
        "report": parsed_report,
        "summary": parsed_summary,
        **extra,
    }


def _has_verification_evidence(text: str) -> bool:
    non_fenced = iter_non_fenced_lines(text)
    non_fenced_map = dict(non_fenced)
    all_lines = text.splitlines()

    for _, line in non_fenced:
        if _NONE_DEFINED_RE.search(line):
            return True

    for lineno, line in non_fenced:
        if not _VERIF_HEADING_RE.match(line):
            continue
        for idx in range(lineno, len(all_lines)):
            next_lineno = idx + 1
            raw = all_lines[idx]
            if next_lineno in non_fenced_map and _HEADING_RE.match(raw):
                break
            stripped = raw.strip()
            if not stripped:
                continue
            if _FENCE_OPEN_RE.match(raw) and set(stripped) <= {"`", "~"}:
                continue
            return True
    return False


def validate_handover(
    handover_path: str | Path,
    expected_head_sha: str,
    *,
    unattended: bool = False,
) -> dict[str, Any]:
    """Validate handover.md existence, Branch tip freshness, verification evidence, and Not run."""
    hp = Path(handover_path)
    if not hp.is_file():
        return {"status": "FIX_NEEDED", "reason": "missing_handover", "handover_path": str(hp)}

    text = hp.read_text(encoding="utf-8")
    if not text.strip():
        return {"status": "FIX_NEEDED", "reason": "missing_handover", "handover_path": str(hp)}

    lines = text.splitlines()
    expected_line = f"Branch tip: {expected_head_sha}"
    if lines[0] != expected_line:
        return {
            "status": "FIX_NEEDED",
            "reason": "stale_or_invalid_branch_tip",
            "expected": expected_head_sha,
            "actual_line": lines[0],
            "handover_path": str(hp),
        }

    if not _has_verification_evidence(text):
        return {
            "status": "FIX_NEEDED",
            "reason": "missing_verification_evidence",
            "handover_path": str(hp),
        }

    not_run = extract_not_run(text)
    if unattended and not_run:
        return {
            "status": "BLOCKED",
            "reason": "unattended_not_run",
            "branch_tip": expected_head_sha,
            "not_run": not_run,
        }

    return {"status": "OK", "branch_tip": expected_head_sha, "not_run": not_run}


def _git_head_sha(runner: GitRunner, worktree: str | Path) -> str:
    head_res = runner(["rev-parse", "HEAD"], worktree)
    if head_res.returncode != 0:
        raise ControlPlaneError(f"git rev-parse HEAD failed: {head_res.stderr.strip()}")
    head_sha = head_res.stdout.strip()
    if not SHA40_RE.match(head_sha):
        raise ControlPlaneError(f"Invalid HEAD SHA returned by git: {head_sha!r}")
    return head_sha


def check_post_a1(
    worktree: str | Path,
    *,
    expected_branch: str,
    base_sha: str,
    prev_tip_sha: str,
    handover_path: str | Path,
    unattended: bool = False,
    report_path: str | Path | None = None,
    git_runner: GitRunner | None = None,
) -> dict[str, Any]:
    """Run deterministic post-A1/A1-fix/A1f/A1-verify checks."""
    runner = git_runner or _default_git_runner

    halt = _check_clean_worktree(runner, worktree)
    if halt is not None:
        return halt

    halt = _check_branch_anchor(runner, worktree, expected_branch)
    if halt is not None:
        return halt

    head_sha = _git_head_sha(runner, worktree)

    base_anc = runner(["merge-base", "--is-ancestor", base_sha, "HEAD"], worktree)
    if base_anc.returncode != 0:
        return {
            "status": "HALT",
            "reason": "base_not_ancestor",
            "head_sha": head_sha,
            "base_sha": base_sha,
        }

    tip_anc = runner(["merge-base", "--is-ancestor", prev_tip_sha, "HEAD"], worktree)
    if tip_anc.returncode != 0:
        return {
            "status": "HALT",
            "reason": "tip_not_ancestor",
            "head_sha": head_sha,
            "prev_tip_sha": prev_tip_sha,
        }

    ho = validate_handover(handover_path, head_sha, unattended=unattended)
    report_not_run: list[str] = []
    if report_path is not None:
        rp = Path(report_path)
        if rp.is_file():
            report_not_run = extract_not_run(rp.read_text(encoding="utf-8"))
    merged_not_run = _merge_unique(ho.get("not_run", []), report_not_run)

    if ho["status"] == "FIX_NEEDED":
        return {**ho, "head_sha": head_sha, "handover_ok": False, "not_run": merged_not_run}

    if ho["status"] == "BLOCKED" or (unattended and merged_not_run):
        return {
            "status": "BLOCKED",
            "reason": "unattended_not_run",
            "head_sha": head_sha,
            "handover_ok": True,
            "not_run": merged_not_run,
        }

    return {
        "status": "OK",
        "head_sha": head_sha,
        "handover_ok": True,
        "not_run": merged_not_run,
    }


def check_non_committing_post_step(
    worktree: str | Path,
    *,
    expected_head_sha: str,
    expected_branch: str | None = None,
    git_runner: GitRunner | None = None,
) -> dict[str, Any]:
    """Verify clean worktree, unchanged branch (if given), and unchanged HEAD."""
    runner = git_runner or _default_git_runner

    halt = _check_clean_worktree(runner, worktree)
    if halt is not None:
        return halt

    if expected_branch is not None:
        halt = _check_branch_anchor(runner, worktree, expected_branch)
        if halt is not None:
            return halt

    head_sha = _git_head_sha(runner, worktree)
    if head_sha != expected_head_sha:
        return {
            "status": "HALT",
            "reason": "head_moved",
            "expected_head_sha": expected_head_sha,
            "head_sha": head_sha,
        }

    return {"status": "OK", "head_sha": head_sha}


def _extract_findings_section(lines: list[str]) -> list[str] | None:
    start: int | None = None
    for idx, line in enumerate(lines):
        if _FINDINGS_SECTION_RE.match(line):
            start = idx + 1
            break
    if start is None:
        return None
    section: list[str] = []
    for line in lines[start:]:
        if _H2_RE.match(line):
            break
        section.append(line)
    return section


def _extract_finding_summaries(lines: list[str]) -> dict[int, str]:
    section = _extract_findings_section(lines)
    prefer_explicit = section is None
    scan_lines = lines if section is None else section

    explicit: dict[int, str] = {}
    bare: dict[int, str] = {}
    for line in scan_lines:
        if _FINDING_RE.match(line) or _ITEM_TRIAGE_RE.match(line):
            continue
        m = _FINDING_BODY_HEADING_RE.match(line) or _FINDING_BODY_LIST_RE.match(line)
        if not m:
            continue
        is_explicit = bool(m.group(1))
        num = int(m.group(2))
        desc = m.group(3).strip().strip("*").strip()
        if not desc:
            continue
        target = explicit if (prefer_explicit and is_explicit) else bare
        target.setdefault(num, desc)
    return {**bare, **explicit} if prefer_explicit else bare


def extract_non_blocking_findings(review_text: str) -> list[dict[str, Any]]:
    """Extract ordered Suggestion/Nitpick findings from B's report or review.md."""
    lines = [line.strip() for _, line in iter_non_fenced_lines(review_text) if line.strip()]
    findings = _parse_findings(lines)
    items = _parse_items(lines, allow_already_answered=False)
    summaries = _extract_finding_summaries(lines)

    results: list[dict[str, Any]] = []
    for num in sorted(findings):
        f = findings[num]
        if f["severity"] not in ("Suggestion", "Nitpick"):
            continue
        item = items.get(num)
        results.append(
            {
                "number": num,
                "severity": f["severity"],
                "status": f["status"],
                "action": item["action"] if item else None,
                "tier": item["tier"] if item else None,
                "resolution": item["resolution"] if item else None,
                "summary": summaries.get(num, ""),
            }
        )
    return results


def _format_non_blocking_section(findings: list[dict[str, Any]]) -> list[str]:
    lines = ["## Non-blocking review notes", ""]
    for f in findings:
        meta = [f["severity"], f["status"]]
        if f.get("action"):
            meta.append(f["action"])
        if f.get("tier"):
            meta.append(f"Tier: {f['tier']}")
        summary = f.get("summary") or "See review.md."
        lines.append(f"- Finding {f['number']} ({', '.join(meta)}): {summary}")
    return lines


def append_non_blocking_to_handover(
    handover_path: str | Path,
    review_text: str,
) -> dict[str, Any]:
    """Atomically and idempotently append/replace `## Non-blocking review notes` in handover.md."""
    hp = Path(handover_path)
    if not hp.is_file():
        raise FileNotFoundError(f"Handover file not found: {hp}")

    findings = extract_non_blocking_findings(review_text)
    if not findings:
        return {"appended": False, "count": 0, "findings": []}

    existing = hp.read_text(encoding="utf-8")
    all_lines = existing.splitlines()
    non_fenced = iter_non_fenced_lines(existing)
    section_lines = _format_non_blocking_section(findings)

    start_idx: int | None = None
    end_idx: int = len(all_lines)
    for lineno, line in non_fenced:
        if start_idx is None:
            if _NON_BLOCKING_HEADING_RE.match(line):
                start_idx = lineno - 1
        else:
            if _H2_RE.match(line):
                end_idx = lineno - 1
                break

    if start_idx is not None:
        prefix = all_lines[:start_idx]
        suffix = all_lines[end_idx:]
        new_lines = prefix + section_lines
        if suffix:
            new_lines.append("")
            new_lines.extend(suffix)
        updated = "\n".join(new_lines) + "\n"
    else:
        base = existing.rstrip("\n")
        section_text = "\n".join(section_lines) + "\n"
        updated = f"{base}\n\n{section_text}" if base else section_text

    atomic_write_text(hp, updated)
    return {"appended": True, "count": len(findings), "findings": findings}
