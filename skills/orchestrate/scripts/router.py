"""Deterministic transition router (`ctl.py next`) for the orchestrate lifecycle."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from archive import archive_stack
from boot import (
    PASS_TO_STEP,
    GitRunner,
    _default_git_runner,
    drift_check,
    locate,
    normalize_step_id,
    reconcile,
)
from budgets import check_budgets, increment_loop_counter, record_dispatch, reset_budgets
from checks import (
    append_non_blocking_to_handover,
    check_non_committing_post_step,
    check_post_a1,
    extract_non_blocking_findings,
    parse_worker_reply,
)
from comments import fetch_comments
from draft import lint_pr_draft, parse_pr_draft
from git_pr import GhRunner, create_branch, default_gh_runner
from nearmiss import detect_unattended
from paths import (
    ControlPlaneError,
    PathValidationError,
    append_decision,
    append_line,
    atomic_write_json,
    atomic_write_text,
    branch_dir,
    get_git_common_dir,
    stack_dir,
    stacks_root,
    utc_now,
    validate_branch_name,
    validate_provisional_path,
    validate_stack_name,
)
from prompts import assemble_prompt
from restack import resolve_snapshot_path, restack_layers, rollback_refs
from state import (
    downgrade_to_attended,
    is_provisional_unattended,
    load_stack,
    load_state,
    new_stack,
    new_state,
    save_stack,
    save_state,
    transition_state,
)

SCRIPT_DIR = Path(__file__).resolve().parent
CTL_SCRIPT = SCRIPT_DIR / "ctl.py"

_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_ADDRESS_RE = re.compile(r"^address\s+#?(\d+)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_REOPEN_RE = re.compile(r"^reopen(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_APPROVE_ITEMS_RE = re.compile(r"\bC(\d+)\b")
_INVENTORY_ITEM_RE = re.compile(r"^##\s+C(\d+)\b.*\n?(?:C\1:[ \t]*([a-z-]+)[ \t]+[—–-][ \t])?", re.MULTILINE)
_FIX_TIER_RE = re.compile(r"^fix\s+(small|large)\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)
_FIX_NUMS_RE = re.compile(r"^fix\s+([\d,\s]+)$", re.IGNORECASE)
_REDRAFT_RE = re.compile(r"^redraft(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_NARROW_RE = re.compile(r"^narrow(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)


# ---------------------------------------------------------------------------
# Action envelope helpers
# ---------------------------------------------------------------------------


def _action(
    action: str,
    *,
    status: str = "OK",
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    branch: str | None = None,
    phase: str | None = None,
    unattended: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": status,
        "action": action,
        "stack_name": stack_name,
        "provisional_path": str(provisional_path) if provisional_path is not None else None,
        "branch": branch,
        "phase": phase,
        "unattended": bool(unattended),
    }
    payload.update(extra)
    return payload


def _halt(
    reason: str,
    *,
    message: str | None = None,
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    branch: str | None = None,
    phase: str | None = None,
    unattended: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    return _action(
        "HALT",
        status="HALT",
        stack_name=stack_name,
        provisional_path=provisional_path,
        branch=branch,
        phase=phase,
        unattended=unattended,
        reason=reason,
        message=message or reason,
        **extra,
    )


def _ask_human(
    touchpoint: str,
    message: str,
    verbs: list[str],
    *,
    resume_line: str | None = None,
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    branch: str | None = None,
    phase: str | None = None,
    unattended: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    return _action(
        "ASK_HUMAN",
        stack_name=stack_name,
        provisional_path=provisional_path,
        branch=branch,
        phase=phase,
        unattended=unattended,
        touchpoint=touchpoint,
        message=message,
        verbs=verbs,
        resume_line=resume_line,
        **extra,
    )


def _blocked_action(
    reason: str,
    *,
    message: str,
    verbs: list[str],
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    branch: str | None = None,
    phase: str | None = "BLOCKED",
    unattended: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    return _action(
        "BLOCKED",
        stack_name=stack_name,
        provisional_path=provisional_path,
        branch=branch,
        phase=phase,
        unattended=unattended,
        reason=reason,
        message=message,
        verbs=verbs,
        **extra,
    )


def _done_action(
    reason: str,
    *,
    message: str | None = None,
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    branch: str | None = None,
    phase: str | None = None,
    unattended: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    return _action(
        "DONE",
        stack_name=stack_name,
        provisional_path=provisional_path,
        branch=branch,
        phase=phase,
        unattended=unattended,
        reason=reason,
        message=message or reason,
        **extra,
    )


# ---------------------------------------------------------------------------
# Transient markers, roadblocks, and budget-gated dispatch
# ---------------------------------------------------------------------------


def _transient_marker(reports_dir: Path, step_id: str) -> Path:
    return reports_dir / "prev" / f"{step_id}-transient-1.md"


def _clear_transient(reports_dir: Path, step_id: str) -> None:
    marker = _transient_marker(reports_dir, step_id)
    if marker.is_file():
        marker.unlink()


def _record_transient(reports_dir: Path, step_id: str, detail: str) -> int:
    marker = _transient_marker(reports_dir, step_id)
    if marker.is_file():
        return 2
    atomic_write_text(marker, detail.rstrip("\n") + "\n")
    return 1


def _append_roadblock(
    path: Path,
    step_id: str,
    reason: str,
    *,
    now: datetime | str | None = None,
) -> None:
    append_line(path, f"{utc_now(now)} {step_id} {reason}")


def _last_roadblock(path: Path) -> tuple[str | None, str | None]:
    if not path.is_file():
        return None, None
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        return None, None
    parts = lines[-1].split(None, 2)
    if len(parts) >= 3:
        return normalize_step_id(parts[1]), parts[2]
    if len(parts) == 2:
        return normalize_step_id(parts[1]), ""
    return None, lines[-1]


def _has_pushed_roadblock(path: Path) -> bool:
    if not path.is_file():
        return False
    return any("PUSHED" in line for line in path.read_text(encoding="utf-8").splitlines())


def _emit_dispatch(
    state_root: Path,
    *,
    step_id: str,
    worktree: str | Path,
    report_path: Path,
    repo_root: str | Path,
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    branch: str | None = None,
    phase: str | None = None,
    unattended: bool = False,
    inputs: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    purpose: str | None = None,
    fix_diff: bool = False,
    pre_branch: bool = False,
    parallel_dispatches: list[dict[str, Any]] | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    if stack_name is not None:
        stack = load_stack(state_root, stack_name)
        bchk = check_budgets(stack, branch=branch, now=now)
        if bchk["status"] == "BUDGET_EXCEEDED":
            reason = f"budget_exceeded: {', '.join(bchk['breached'])}"
            if branch is not None:
                b_dir = branch_dir(state_root, branch)
                if (b_dir / "state.json").is_file():
                    st = load_state(state_root, branch)
                    if st["lifecycle"]["phase"] != "BLOCKED":
                        st = transition_state(st, "BLOCKED", now=now)
                        save_state(state_root, branch, st, now=now)
                    _append_roadblock(b_dir / "roadblocks.md", step_id, reason, now=now)
                    return _blocked_action(
                        "budget_exceeded",
                        message=f"Dispatch budget exceeded ({', '.join(bchk['breached'])}).",
                        verbs=["retry", "attend", "abandon"],
                        stack_name=stack_name,
                        branch=branch,
                        phase="BLOCKED",
                        unattended=bool(stack.get("unattended")),
                        budgets=bchk,
                    )
            stack["blocked"] = "budget_exceeded"
            save_stack(state_root, stack_name, stack, now=now)
            return _blocked_action(
                "budget_exceeded",
                message=f"Stack dispatch budget exceeded ({', '.join(bchk['breached'])}).",
                verbs=["retry", "attend", "abandon"],
                stack_name=stack_name,
                branch=branch,
                phase=stack.get("phase"),
                unattended=bool(stack.get("unattended")),
                budgets=bchk,
            )
        record_dispatch(state_root, stack_name, branch=branch, now=now)

    opt_map = dict(options or {})
    if purpose is not None:
        opt_map.setdefault("purpose", purpose)
    if fix_diff:
        opt_map["fix_diff"] = True

    assembled = assemble_prompt(
        step_id,
        worktree=worktree,
        report_path=report_path,
        repo_root=repo_root,
        branch=branch,
        inputs=inputs,
        options=opt_map,
    )
    extra: dict[str, Any] = dict(assembled)
    if purpose is not None:
        extra["purpose"] = purpose
    if fix_diff:
        extra["fix_diff"] = True
    if pre_branch:
        extra["pre_branch"] = True
    if parallel_dispatches is not None:
        extra["parallel_dispatches"] = parallel_dispatches
    return _action(
        "DISPATCH",
        stack_name=stack_name,
        provisional_path=provisional_path,
        branch=branch,
        phase=phase,
        unattended=unattended,
        **extra,
    )


# ---------------------------------------------------------------------------
# Git / naming / artifact helpers
# ---------------------------------------------------------------------------


def _detect_trunk(
    worktree: str | Path,
    explicit_trunk: str | None,
    git: GitRunner,
) -> str:
    if explicit_trunk:
        return explicit_trunk
    res = git(["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], worktree)
    if res.returncode == 0:
        ref = res.stdout.strip()
        prefix = "refs/remotes/origin/"
        if ref.startswith(prefix) and ref[len(prefix) :]:
            return ref[len(prefix) :]
    for candidate in ("main", "master"):
        chk = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{candidate}"], worktree)
        if chk.returncode == 0:
            return candidate
    return "main"


def _repo_name(worktree: str | Path, state_root: Path) -> str:
    try:
        common = get_git_common_dir(worktree=worktree)
        name = Path(common).parent.name
        if name:
            return name
    except PathValidationError:
        pass
    return state_root.name or "repo"


def _slugify_stack_name(raw: str) -> str:
    text = raw.strip().lower()
    if "/" in text:
        text = text.split("/", 1)[1]
    slug = _SLUG_NON_ALNUM_RE.sub("-", text).strip("-")
    if not slug:
        slug = "work"
    slug = slug[:40].rstrip("-")
    if not slug or slug in ("stacks", "archive"):
        slug = "work-stack"
    return slug


def _derive_unique_stack_name(raw: str, state_root: Path) -> tuple[str, bool]:
    base = _slugify_stack_name(raw)
    validate_stack_name(base)
    if not (stacks_root(state_root) / base).exists():
        return base, False
    return base, True


def _validate_proposed_branch(
    worktree: str | Path,
    state_root: Path,
    branch: str,
    git: GitRunner,
) -> tuple[bool, str | None]:
    try:
        validate_branch_name(branch)
    except PathValidationError as exc:
        return False, str(exc)

    chk = git(["check-ref-format", "--branch", branch], worktree)
    if chk.returncode != 0:
        return False, f"Invalid git branch name: {branch!r}"

    ref = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], worktree)
    if ref.returncode == 0:
        return False, f"Local branch {branch!r} already exists"

    b_dir = branch_dir(state_root, branch)
    if (b_dir / "state.json").exists():
        return False, f"State directory for {branch!r} already exists"

    return True, None


def _git_head(worktree: str | Path, git: GitRunner) -> str:
    res = git(["rev-parse", "HEAD"], worktree)
    if res.returncode != 0:
        raise ControlPlaneError(f"git rev-parse HEAD failed: {res.stderr.strip()}")
    return res.stdout.strip()


def _is_ancestor(worktree: str | Path, ancestor: str, descendant: str, git: GitRunner) -> bool:
    res = git(["merge-base", "--is-ancestor", ancestor, descendant], worktree)
    return res.returncode == 0


def _has_unrecommended_needs_you(resolve_path: Path) -> bool:
    if not resolve_path.is_file():
        return False
    text = resolve_path.read_text(encoding="utf-8")
    in_needs = False
    items: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if re.match(r"^##\s+Needs you\s*$", line, re.IGNORECASE):
            in_needs = True
            continue
        if in_needs and line.startswith("## "):
            break
        if in_needs and line:
            items.append(line)
    if not items:
        return False
    if len(items) == 1 and items[0].lower() in ("none", "none.", "- none"):
        return False
    joined = "\n".join(items).lower()
    return "recommended:" not in joined and "recommend" not in joined


def _write_fix_input(
    path: Path,
    *,
    step_id: str,
    source: str,
    selected: list[int] | None = None,
    details: str = "",
) -> None:
    lines: list[str] = []
    if selected is not None:
        lines.append("Selected: " + ", ".join(str(n) for n in selected))
        lines.append("")
    lines.append(f"## {step_id}")
    lines.append(details.strip() if details.strip() else "Address the selected items.")
    lines.append("")
    lines.append("## Source")
    lines.append(source.strip() if source.strip() else "None.")
    atomic_write_text(path, "\n".join(lines) + "\n")


def _file_mtime(path: Path) -> float:
    return path.stat().st_mtime if path.is_file() else -1.0


def _is_review_round_rebase_skip(state: dict[str, Any], b_dir: Path) -> bool:
    return (b_dir / "comments.md").is_file() or state["artifacts"].get("last_verdict") == "REQUEST CHANGES"


def _delete_tree(path: Path) -> bool:
    if path.exists():
        shutil.rmtree(path)
        return True
    return False


# ---------------------------------------------------------------------------
# Pre-branch provisional helpers & routing
# ---------------------------------------------------------------------------


def _prov_meta_path(prov_dir: Path) -> Path:
    return prov_dir / ".start-meta.json"


def _load_prov_meta(prov_dir: Path) -> dict[str, Any]:
    mp = _prov_meta_path(prov_dir)
    if not mp.is_file():
        return {}
    return json.loads(mp.read_text(encoding="utf-8"))


def _save_prov_meta(prov_dir: Path, data: dict[str, Any]) -> None:
    atomic_write_json(_prov_meta_path(prov_dir), data)


def _record_unattended_opt_in(decisions_path: Path, reason: str, *, now: datetime | str | None = None) -> None:
    append_decision(
        decisions_path,
        touchpoint="Start",
        branch="-",
        reply="unattended",
        ruling="unattended opt-in confirmed; gates auto-answer unless a stop condition fires",
        reason=reason,
        cost_if_wrong="run can be downgraded to attended mode at any time with 'attend'",
        now=now,
    )


def _start_new_requirement(
    state_root: Path,
    *,
    requirement: str,
    worktree: str | Path,
    repo_root: str | Path,
    trunk: str | None,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    s_root = stacks_root(state_root)
    s_root.mkdir(parents=True, exist_ok=True)
    prov_dir = Path(tempfile.mkdtemp(prefix=".start.", dir=str(s_root))).resolve()
    req_path = prov_dir / "requirements.md"
    atomic_write_text(req_path, requirement.rstrip("\n") + "\n")

    nm = detect_unattended(requirement)
    meta: dict[str, Any] = {
        "escalation": nm["escalation"],
        "near_miss_pending": nm["status"] == "near_miss",
        "trunk": _detect_trunk(worktree, trunk, git),
    }

    unattended = False
    if nm["status"] == "opt_in":
        unattended = True
        _record_unattended_opt_in(prov_dir / "decisions.md", nm["reason"] or "opt_in", now=now)
    _save_prov_meta(prov_dir, meta)

    if nm["status"] == "near_miss":
        return _ask_human(
            "Start",
            f"Detected possible unattended opt-in near-miss ({nm['matched_line']!r}). Run unattended?",
            ["yes", "no"],
            resume_line=f"Provisional: {prov_dir}",
            provisional_path=prov_dir,
            phase="START",
            unattended=False,
            near_miss=nm,
        )

    return _dispatch_initial_provisional(
        state_root,
        prov_dir,
        meta,
        worktree=worktree,
        repo_root=repo_root,
        unattended=unattended,
        git=git,
        now=now,
    )


def _materialize_stack_from_provisional(
    state_root: Path,
    prov_dir: Path,
    stack_name: str,
    *,
    trunk: str,
    phase: str,
    unattended: bool,
    layers: list[dict[str, Any]] | None,
    active_layer_index: int | None,
    worktree: str | Path,
    now: datetime | str | None,
) -> Path:
    validate_stack_name(stack_name)
    dest = stack_dir(state_root, stack_name)
    if dest.exists():
        raise ControlPlaneError(f"Stack directory already exists: {dest}")
    shutil.move(str(prov_dir), str(dest))
    meta_file = _prov_meta_path(dest)
    if meta_file.is_file():
        meta_file.unlink()
    try:
        common_dir = get_git_common_dir(worktree=worktree)
    except PathValidationError:
        common_dir = None
    stack_data = new_stack(
        stack_name,
        trunk,
        git_common_dir=common_dir,
        phase=phase,
        unattended=unattended,
        layers=layers,
        active_layer_index=active_layer_index,
        now=now,
    )
    save_stack(state_root, stack_name, stack_data, now=now)
    return dest


def _dispatch_initial_provisional(
    state_root: Path,
    prov_dir: Path,
    meta: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    unattended: bool,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    req_path = prov_dir / "requirements.md"
    esc = meta.get("escalation")
    trunk = meta.get("trunk") or _detect_trunk(worktree, None, git)

    if esc == "full":
        meta["expected_step"] = "story"
        _save_prov_meta(prov_dir, meta)
        return _emit_dispatch(
            state_root,
            step_id="story",
            worktree=worktree,
            report_path=prov_dir / "reports" / "story.md",
            repo_root=repo_root,
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
            inputs={"requirements": str(req_path)},
            pre_branch=True,
            now=now,
        )

    if esc == "stacked":
        return _materialize_for_decompose(
            state_root,
            prov_dir,
            meta,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            now=now,
        )

    meta["expected_step"] = "plan"
    _save_prov_meta(prov_dir, meta)
    return _emit_dispatch(
        state_root,
        step_id="plan",
        worktree=worktree,
        report_path=prov_dir / "reports" / "plan.md",
        repo_root=repo_root,
        provisional_path=prov_dir,
        phase="START",
        unattended=unattended,
        inputs={"requirements": str(req_path)},
        options={"plan_path": str(prov_dir / "plan.md")},
        pre_branch=True,
        now=now,
    )


def _finalize_fast_path_branch(
    state_root: Path,
    prov_dir: Path,
    meta: dict[str, Any],
    *,
    proposed_branch: str,
    worktree: str | Path,
    repo_root: str | Path,
    unattended: bool,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    ok, err = _validate_proposed_branch(worktree, state_root, proposed_branch, git)
    if not ok:
        meta["pending_branch_confirmation"] = True
        meta["proposed_branch"] = proposed_branch
        _save_prov_meta(prov_dir, meta)
        return _ask_human(
            "Branch",
            f"Proposed branch {proposed_branch!r} is invalid or unavailable ({err}). Provide a branch name.",
            ["<branch-name>", "abandon"],
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
        )

    stack_name = meta.get("confirmed_stack_name")
    if not stack_name:
        candidate, conflict = _derive_unique_stack_name(proposed_branch, state_root)
        if conflict:
            meta["pending_stack_name_for"] = "fast_path"
            meta["proposed_branch"] = proposed_branch
            _save_prov_meta(prov_dir, meta)
            return _ask_human(
                "Stack name",
                f"Derived stack name {candidate!r} already exists. Provide a unique stack name.",
                ["<stack-name>", "abandon"],
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
            )
        stack_name = candidate

    trunk = meta.get("trunk") or _detect_trunk(worktree, None, git)
    vacuous_resolve = bool(meta.get("vacuous_resolve_failure"))

    br_res = create_branch(
        worktree,
        proposed_branch,
        trunk,
        git_runner=git,
        gh_runner=gh,
    )
    if br_res["status"] != "OK":
        return _halt(
            br_res.get("reason", "branch_create_failed"),
            message=br_res.get("error", "Failed to create branch"),
            provisional_path=prov_dir,
            branch=proposed_branch,
            phase="START",
            unattended=unattended,
            detail=br_res,
        )

    layers = [{"index": 0, "branch": proposed_branch, "scope": "", "pr": None, "status": "ACTIVE"}]
    s_dir = _materialize_stack_from_provisional(
        state_root,
        prov_dir,
        stack_name,
        trunk=trunk,
        phase="LAYERS",
        unattended=unattended,
        layers=layers,
        active_layer_index=0,
        worktree=worktree,
        now=now,
    )

    b_dir = branch_dir(state_root, proposed_branch)
    b_dir.mkdir(parents=True, exist_ok=True)
    moved_plan = s_dir / "plan.md"
    if moved_plan.is_file():
        shutil.move(str(moved_plan), str(b_dir / "plan.md"))
    moved_resolve = s_dir / "resolve.md"
    if moved_resolve.is_file():
        shutil.move(str(moved_resolve), str(b_dir / "resolve.md"))
    if vacuous_resolve:
        atomic_write_text(b_dir / ".vacuous-resolve", "1\n")

    st = new_state(
        _repo_name(worktree, state_root),
        proposed_branch,
        br_res["target_branch"],
        br_res["base_sha"],
        br_res["branch_tip_sha"],
        phase="WAITING_PLAN_APPROVAL",
        pass_name="plan",
        now=now,
    )
    save_state(state_root, proposed_branch, st, now=now)

    stack = load_stack(state_root, stack_name)
    return _route_waiting_plan_approval(
        state_root,
        stack,
        st,
        worktree=worktree,
        repo_root=repo_root,
        human_reply=None,
        now=now,
    )


def _block_layer(
    state_root: Path,
    *,
    stack_name: str,
    branch: str,
    state: dict[str, Any],
    step_id: str,
    reason: str,
    roadblock_detail: str,
    message: str,
    verbs: list[str],
    unattended: bool,
    now: datetime | str | None,
    **extra: Any,
) -> dict[str, Any]:
    b_dir = branch_dir(state_root, branch)
    state = transition_state(state, "BLOCKED", now=now)
    save_state(state_root, branch, state, now=now)
    _append_roadblock(b_dir / "roadblocks.md", step_id, roadblock_detail, now=now)
    return _blocked_action(
        reason,
        message=message,
        verbs=verbs,
        stack_name=stack_name,
        branch=branch,
        phase="BLOCKED",
        unattended=unattended,
        **extra,
    )


def _route_fix_feedback(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    reply: str,
    step_id: str,
    source_path: Path,
    allow_short: bool,
    reset_retries: bool,
    gate_2: bool | None,
    worktree: str | Path,
    repo_root: str | Path,
    now: datetime | str | None,
) -> dict[str, Any]:
    branch = state["git_anchor"]["branch"]
    b_dir = branch_dir(state_root, branch)
    m_tier = _FIX_TIER_RE.match(reply)
    m_nums = _FIX_NUMS_RE.match(reply)

    if not allow_short or (m_tier and m_tier.group(1).lower() == "large"):
        fb = m_tier.group(2).strip() if m_tier else reply
        atomic_write_text(b_dir / "plan-feedback.md", fb + "\n")
        state = transition_state(
            state,
            "PLANNING",
            gate_2=gate_2,
            reset_retries=reset_retries,
            now=now,
        )
        save_state(state_root, branch, state, now=now)
        return _dispatch_layer_plan(
            state_root, stack, state, worktree=worktree, repo_root=repo_root, replan=True, now=now
        )

    selected: list[int] | None = None
    details = reply
    if m_nums:
        selected = [int(x) for x in re.findall(r"\d+", m_nums.group(1))]
        details = f"Address selected items: {selected}"
    elif m_tier:
        details = m_tier.group(2).strip()
    source = source_path.read_text(encoding="utf-8") if source_path.is_file() else ""
    _write_fix_input(
        b_dir / "fix-input.md",
        step_id=step_id,
        source=source,
        selected=selected,
        details=details,
    )
    state = transition_state(
        state,
        "IMPLEMENTING",
        pass_name="short",
        gate_2=gate_2,
        reset_retries=reset_retries,
        now=now,
    )
    save_state(state_root, branch, state, now=now)
    return _dispatch_committing_step(
        state_root, stack, state, "A1f", worktree=worktree, repo_root=repo_root, now=now
    )


def _route_provisional(
    state_root: Path,
    prov_dir: Path,
    *,
    worktree: str | Path,
    repo_root: str | Path,
    step: str | None,
    report_path: str | Path | None,
    worker_reply: str | None,
    human_reply: str | None,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    meta = _load_prov_meta(prov_dir)
    unattended = is_provisional_unattended(prov_dir)
    req_path = prov_dir / "requirements.md"
    reports_dir = prov_dir / "reports"
    trunk = meta.get("trunk") or _detect_trunk(worktree, None, git)

    if meta.get("near_miss_pending"):
        if not human_reply:
            return _ask_human(
                "Start",
                "Confirm whether to run unattended (`yes`) or attended (`no`).",
                ["yes", "no"],
                provisional_path=prov_dir,
                phase="START",
                unattended=False,
            )
        meta["near_miss_pending"] = False
        if human_reply.strip().lower() == "yes":
            unattended = True
            _record_unattended_opt_in(prov_dir / "decisions.md", "near_miss_confirmed", now=now)
        _save_prov_meta(prov_dir, meta)
        return _dispatch_initial_provisional(
            state_root,
            prov_dir,
            meta,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            git=git,
            now=now,
        )

    if meta.get("pending_branch_confirmation"):
        if not human_reply or not human_reply.strip():
            return _ask_human(
                "Branch",
                "Provide a valid, unused Conventional Commits branch name.",
                ["<branch-name>", "abandon"],
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
            )
        meta["pending_branch_confirmation"] = False
        proposed = human_reply.strip()
        meta["proposed_branch"] = proposed
        _save_prov_meta(prov_dir, meta)
        return _finalize_fast_path_branch(
            state_root,
            prov_dir,
            meta,
            proposed_branch=proposed,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            git=git,
            gh=gh,
            now=now,
        )

    if meta.get("pending_stack_name_for"):
        if not human_reply or not human_reply.strip():
            return _ask_human(
                "Stack name",
                "Provide a unique stack name matching ^[a-z0-9][a-z0-9-]{0,39}$.",
                ["<stack-name>", "abandon"],
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
            )
        chosen = human_reply.strip()
        try:
            validate_stack_name(chosen)
        except PathValidationError as exc:
            return _ask_human(
                "Stack name",
                f"Invalid stack name ({exc}). Provide another name.",
                ["<stack-name>", "abandon"],
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
            )
        if (stacks_root(state_root) / chosen).exists():
            return _ask_human(
                "Stack name",
                f"Stack {chosen!r} already exists. Provide another name.",
                ["<stack-name>", "abandon"],
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
            )
        target_flow = meta.pop("pending_stack_name_for")
        meta["confirmed_stack_name"] = chosen
        _save_prov_meta(prov_dir, meta)
        if target_flow == "fast_path":
            return _finalize_fast_path_branch(
                state_root,
                prov_dir,
                meta,
                proposed_branch=meta["proposed_branch"],
                worktree=worktree,
                repo_root=repo_root,
                unattended=unattended,
                git=git,
                gh=gh,
                now=now,
            )
        s_dir = _materialize_stack_from_provisional(
            state_root,
            prov_dir,
            chosen,
            trunk=trunk,
            phase="STACK_DECOMPOSITION",
            unattended=unattended,
            layers=[],
            active_layer_index=None,
            worktree=worktree,
            now=now,
        )
        inputs: dict[str, Any] = {"requirements": str(s_dir / "requirements.md")}
        if (s_dir / "resolve.md").is_file():
            inputs["stack_resolve"] = str(s_dir / "resolve.md")
        return _emit_dispatch(
            state_root,
            step_id="decompose",
            worktree=worktree,
            report_path=s_dir / "reports" / "decompose.md",
            repo_root=repo_root,
            stack_name=chosen,
            phase="STACK_DECOMPOSITION",
            unattended=unattended,
            inputs=inputs,
            now=now,
        )

    if meta.get("pending_start_confirmation"):
        if human_reply and human_reply.strip():
            reply = human_reply.strip()
            if reply.lower() not in ("start", "approve", "yes", "continue"):
                append_line(req_path, f"\n## Answers\n{reply}")
            meta["pending_start_confirmation"] = False
            _save_prov_meta(prov_dir, meta)
            return _materialize_for_decompose(
                state_root,
                prov_dir,
                meta,
                worktree=worktree,
                repo_root=repo_root,
                unattended=unattended,
                now=now,
            )
        return _ask_human(
            "Start",
            "Story review complete. Reply `start` to proceed to decomposition, or provide answers.",
            ["start", "<answers>", "attend", "abandon"],
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
        )

    if worker_reply is None:
        expected_step = meta.get("expected_step")
        if expected_step:
            return _redispatch_provisional_step(
                state_root,
                prov_dir,
                meta,
                expected_step,
                purpose=meta.get("expected_purpose"),
                worktree=worktree,
                repo_root=repo_root,
                unattended=unattended,
                now=now,
            )
        return _dispatch_initial_provisional(
            state_root,
            prov_dir,
            meta,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            git=git,
            now=now,
        )

    active_step = step or meta.get("expected_step") or "plan"
    purpose = meta.get("expected_purpose")
    eff_report = Path(report_path) if report_path else None
    parsed = parse_worker_reply(
        active_step,
        worker_reply,
        report_path=eff_report,
        purpose=purpose,
        pre_branch=(active_step == "plan"),
    )

    if parsed.get("transient"):
        attempt = _record_transient(reports_dir, active_step, worker_reply)
        if attempt == 1:
            return _redispatch_provisional_step(
                state_root,
                prov_dir,
                meta,
                active_step,
                purpose=purpose,
                worktree=worktree,
                repo_root=repo_root,
                unattended=unattended,
                now=now,
            )
        if active_step == "resolve":
            meta["vacuous_resolve_failure"] = True
            _save_prov_meta(prov_dir, meta)
            if purpose == "plan":
                return _finalize_fast_path_branch(
                    state_root,
                    prov_dir,
                    meta,
                    proposed_branch=meta.get("proposed_branch", ""),
                    worktree=worktree,
                    repo_root=repo_root,
                    unattended=unattended,
                    git=git,
                    gh=gh,
                    now=now,
                )
            meta["pending_start_confirmation"] = True
            _save_prov_meta(prov_dir, meta)
            return _ask_human(
                "Start",
                "Resolve failed transiently twice (vacuous resolve failure); human review required.",
                ["start", "<answers>", "abandon"],
                provisional_path=prov_dir,
                phase="START",
                unattended=False,
                vacuous_resolve_failure=True,
            )
        return _halt(
            "transient_retry_exhausted",
            message=f"Pre-branch step {active_step} failed transiently twice: {parsed.get('reason')}",
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
            detail=parsed,
        )

    _clear_transient(reports_dir, active_step)

    if parsed.get("stopped"):
        if active_step == "resolve":
            meta["vacuous_resolve_failure"] = True
            _save_prov_meta(prov_dir, meta)
            if purpose == "plan":
                return _finalize_fast_path_branch(
                    state_root,
                    prov_dir,
                    meta,
                    proposed_branch=meta.get("proposed_branch", ""),
                    worktree=worktree,
                    repo_root=repo_root,
                    unattended=unattended,
                    git=git,
                    gh=gh,
                    now=now,
                )
            meta["pending_start_confirmation"] = True
            _save_prov_meta(prov_dir, meta)
            return _ask_human(
                "Start",
                "Resolve returned STOPPED (vacuous resolve failure); human review required.",
                ["start", "<answers>", "abandon"],
                provisional_path=prov_dir,
                phase="START",
                unattended=False,
                vacuous_resolve_failure=True,
            )
        return _halt(
            "worker_stopped",
            message=f"Pre-branch step {active_step} returned STOPPED: {parsed.get('summary') or ''}",
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
            detail=parsed,
        )

    if active_step == "plan":
        escalation = parsed["escalation"]
        if escalation == "high-ambiguity":
            meta["expected_step"] = "story"
            meta.pop("expected_purpose", None)
            _save_prov_meta(prov_dir, meta)
            return _emit_dispatch(
                state_root,
                step_id="story",
                worktree=worktree,
                report_path=reports_dir / "story.md",
                repo_root=repo_root,
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
                inputs={"requirements": str(req_path)},
                pre_branch=True,
                now=now,
            )

        if escalation == "multi-pr":
            return _materialize_for_decompose(
                state_root,
                prov_dir,
                meta,
                worktree=worktree,
                repo_root=repo_root,
                unattended=unattended,
                now=now,
            )

        proposed_branch = parsed["branch"]
        meta["proposed_branch"] = proposed_branch
        if parsed["open_items"] > 0 and not meta.get("plan_resolved"):
            meta["expected_step"] = "resolve"
            meta["expected_purpose"] = "plan"
            _save_prov_meta(prov_dir, meta)
            return _emit_dispatch(
                state_root,
                step_id="resolve",
                worktree=worktree,
                report_path=reports_dir / "resolve-plan.md",
                repo_root=repo_root,
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
                inputs={
                    "requirements": str(req_path),
                    "plan": str(prov_dir / "plan.md"),
                    "source": str(prov_dir / "plan.md"),
                    "item_kind": "plan",
                },
                purpose="plan",
                pre_branch=True,
                now=now,
            )

        _save_prov_meta(prov_dir, meta)
        return _finalize_fast_path_branch(
            state_root,
            prov_dir,
            meta,
            proposed_branch=proposed_branch,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            git=git,
            gh=gh,
            now=now,
        )

    if active_step == "resolve" and purpose == "plan":
        if eff_report and eff_report.is_file():
            shutil.copyfile(eff_report, prov_dir / "resolve.md")
        meta["plan_resolved"] = True
        plan_changes = parsed.get("plan_changes", 0)
        if plan_changes > 0 and not meta.get("pre_branch_plan_redispatched"):
            meta["pre_branch_plan_redispatched"] = True
            meta["expected_step"] = "plan"
            meta.pop("expected_purpose", None)
            _save_prov_meta(prov_dir, meta)
            return _emit_dispatch(
                state_root,
                step_id="plan",
                worktree=worktree,
                report_path=reports_dir / "plan-redispatch.md",
                repo_root=repo_root,
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
                inputs={
                    "requirements": str(req_path),
                    "prior_plan": str(prov_dir / "plan.md"),
                    "branch_resolve": str(prov_dir / "resolve.md"),
                },
                options={
                    "plan_path": str(prov_dir / "plan.md"),
                    "planning_redispatch": True,
                },
                pre_branch=True,
                now=now,
            )
        _save_prov_meta(prov_dir, meta)
        return _finalize_fast_path_branch(
            state_root,
            prov_dir,
            meta,
            proposed_branch=meta["proposed_branch"],
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            git=git,
            gh=gh,
            now=now,
        )

    if active_step == "story":
        if parsed["open_items"] > 0:
            meta["expected_step"] = "resolve"
            meta["expected_purpose"] = "story"
            _save_prov_meta(prov_dir, meta)
            return _emit_dispatch(
                state_root,
                step_id="resolve",
                worktree=worktree,
                report_path=reports_dir / "resolve-story.md",
                repo_root=repo_root,
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
                inputs={
                    "requirements": str(req_path),
                    "source": str(eff_report or (reports_dir / "story.md")),
                    "item_kind": "story",
                },
                purpose="story",
                pre_branch=True,
                now=now,
            )
        return _handle_start_confirmation(
            state_root,
            prov_dir,
            meta,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            now=now,
        )

    if active_step == "resolve" and purpose == "story":
        if eff_report and eff_report.is_file():
            shutil.copyfile(eff_report, prov_dir / "resolve.md")
        return _handle_start_confirmation(
            state_root,
            prov_dir,
            meta,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            now=now,
        )

    raise ControlPlaneError(f"Unexpected pre-branch step: {active_step!r}")


def _redispatch_provisional_step(
    state_root: Path,
    prov_dir: Path,
    meta: dict[str, Any],
    step_id: str,
    *,
    purpose: str | None,
    worktree: str | Path,
    repo_root: str | Path,
    unattended: bool,
    now: datetime | str | None,
) -> dict[str, Any]:
    req_path = prov_dir / "requirements.md"
    reports_dir = prov_dir / "reports"
    if step_id == "plan":
        if meta.get("pre_branch_plan_redispatched") and (prov_dir / "resolve.md").is_file():
            return _emit_dispatch(
                state_root,
                step_id="plan",
                worktree=worktree,
                report_path=reports_dir / "plan-redispatch.md",
                repo_root=repo_root,
                provisional_path=prov_dir,
                phase="START",
                unattended=unattended,
                inputs={
                    "requirements": str(req_path),
                    "prior_plan": str(prov_dir / "plan.md"),
                    "branch_resolve": str(prov_dir / "resolve.md"),
                },
                options={
                    "plan_path": str(prov_dir / "plan.md"),
                    "planning_redispatch": True,
                },
                pre_branch=True,
                now=now,
            )
        return _emit_dispatch(
            state_root,
            step_id="plan",
            worktree=worktree,
            report_path=reports_dir / "plan.md",
            repo_root=repo_root,
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
            inputs={"requirements": str(req_path)},
            options={"plan_path": str(prov_dir / "plan.md")},
            pre_branch=True,
            now=now,
        )
    if step_id == "story":
        return _emit_dispatch(
            state_root,
            step_id="story",
            worktree=worktree,
            report_path=reports_dir / "story.md",
            repo_root=repo_root,
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
            inputs={"requirements": str(req_path)},
            pre_branch=True,
            now=now,
        )
    eff_purpose = purpose or "story"
    if eff_purpose == "plan":
        resolve_inputs: dict[str, Any] = {
            "requirements": str(req_path),
            "plan": str(prov_dir / "plan.md"),
            "source": str(prov_dir / "plan.md"),
            "item_kind": "plan",
        }
    else:
        resolve_inputs = {
            "requirements": str(req_path),
            "source": str(reports_dir / "story.md"),
            "item_kind": eff_purpose,
        }
    return _emit_dispatch(
        state_root,
        step_id="resolve",
        worktree=worktree,
        report_path=reports_dir / f"resolve-{eff_purpose}.md",
        repo_root=repo_root,
        provisional_path=prov_dir,
        phase="START",
        unattended=unattended,
        inputs=resolve_inputs,
        purpose=eff_purpose,
        pre_branch=True,
        now=now,
    )


def _handle_start_confirmation(
    state_root: Path,
    prov_dir: Path,
    meta: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    unattended: bool,
    now: datetime | str | None,
) -> dict[str, Any]:
    resolve_path = prov_dir / "resolve.md"
    stop = bool(meta.get("vacuous_resolve_failure")) or _has_unrecommended_needs_you(resolve_path)
    if unattended and not stop:
        append_decision(
            prov_dir / "decisions.md",
            touchpoint="Start",
            branch="-",
            reply="start",
            ruling="auto-answered Start confirmation in unattended mode",
            reason="all story open items settled or carry recommended options",
            cost_if_wrong="can narrow or abandon at Split approval",
            now=now,
        )
        return _materialize_for_decompose(
            state_root,
            prov_dir,
            meta,
            worktree=worktree,
            repo_root=repo_root,
            unattended=unattended,
            now=now,
        )
    meta["pending_start_confirmation"] = True
    _save_prov_meta(prov_dir, meta)
    return _ask_human(
        "Start",
        "Story review ready. Reply `start` to decompose into layers, or provide answers.",
        ["start", "<answers>", "attend", "abandon"],
        provisional_path=prov_dir,
        phase="START",
        unattended=unattended,
    )


def _materialize_for_decompose(
    state_root: Path,
    prov_dir: Path,
    meta: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    unattended: bool,
    now: datetime | str | None,
) -> dict[str, Any]:
    req_path = prov_dir / "requirements.md"
    first_line = req_path.read_text(encoding="utf-8").splitlines()[0] if req_path.is_file() else "stack"
    trunk = meta.get("trunk") or "main"
    candidate, conflict = _derive_unique_stack_name(first_line, state_root)
    if conflict:
        meta["pending_stack_name_for"] = "decompose"
        _save_prov_meta(prov_dir, meta)
        return _ask_human(
            "Stack name",
            f"Derived stack name {candidate!r} already exists. Provide a unique stack name.",
            ["<stack-name>", "abandon"],
            provisional_path=prov_dir,
            phase="START",
            unattended=unattended,
        )
    s_dir = _materialize_stack_from_provisional(
        state_root,
        prov_dir,
        candidate,
        trunk=trunk,
        phase="STACK_DECOMPOSITION",
        unattended=unattended,
        layers=[],
        active_layer_index=None,
        worktree=worktree,
        now=now,
    )
    inputs: dict[str, Any] = {"requirements": str(s_dir / "requirements.md")}
    if (s_dir / "resolve.md").is_file():
        inputs["stack_resolve"] = str(s_dir / "resolve.md")
    return _emit_dispatch(
        state_root,
        step_id="decompose",
        worktree=worktree,
        report_path=s_dir / "reports" / "decompose.md",
        repo_root=repo_root,
        stack_name=candidate,
        phase="STACK_DECOMPOSITION",
        unattended=unattended,
        inputs=inputs,
        now=now,
    )


# ---------------------------------------------------------------------------
# Stack-level phase handlers
# ---------------------------------------------------------------------------


def _activate_layer(
    state_root: Path,
    stack: dict[str, Any],
    layer_index: int,
    *,
    worktree: str | Path,
    repo_root: str | Path,
    live_pr_states: dict[str, dict[str, Any]] | None = None,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    unattended = bool(stack.get("unattended"))
    layers = stack["layers"]
    layer = layers[layer_index]
    branch = layer["branch"]
    trunk = stack["trunk"]

    parent: str | None = None
    open_layers: list[str] = []
    has_merged_lower = False
    for prev in layers[:layer_index]:
        prev_pr_state = (live_pr_states or {}).get(prev["branch"], {}).get("state")
        if prev.get("status") == "MERGED" or prev_pr_state == "MERGED":
            has_merged_lower = True
        elif prev.get("status") == "RELEASED":
            open_layers.append(prev["branch"])
            parent = prev["branch"]
    stacked = len(layers) > 1

    br_res = create_branch(
        worktree,
        branch,
        trunk,
        parent=parent,
        stacked=stacked,
        open_layers=open_layers or None,
        has_merged_lower=has_merged_lower,
        git_runner=git,
        gh_runner=gh,
    )
    if br_res["status"] != "OK":
        return _halt(
            br_res.get("reason", "branch_create_failed"),
            message=br_res.get("error", f"Failed to create branch {branch}"),
            stack_name=stack_name,
            branch=branch,
            phase="LAYERS",
            unattended=unattended,
            detail=br_res,
        )

    layer["status"] = "ACTIVE"
    stack["phase"] = "LAYERS"
    stack["active_layer_index"] = layer_index
    stack = save_stack(state_root, stack_name, stack, now=now)

    st = new_state(
        _repo_name(worktree, state_root),
        branch,
        br_res["target_branch"],
        br_res["base_sha"],
        br_res["branch_tip_sha"],
        phase="PLANNING",
        pass_name="plan",
        now=now,
    )
    save_state(state_root, branch, st, now=now)
    return _dispatch_layer_plan(
        state_root,
        stack,
        st,
        worktree=worktree,
        repo_root=repo_root,
        now=now,
    )


def _route_stack_decomposition(
    state_root: Path,
    stack: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    report_path: str | Path | None,
    worker_reply: str | None,
    human_reply: str | None = None,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    s_dir = stack_dir(state_root, stack_name)
    unattended = bool(stack.get("unattended"))
    reports_dir = s_dir / "reports"

    if worker_reply is None:
        if human_reply:
            m_narrow = _NARROW_RE.match(human_reply.strip())
            if m_narrow:
                direction = (m_narrow.group(1) or "").strip()
                if direction:
                    append_line(s_dir / "requirements.md", f"\n## Split feedback\n{direction}")
        inputs: dict[str, Any] = {"requirements": str(s_dir / "requirements.md")}
        if (s_dir / "resolve.md").is_file():
            inputs["stack_resolve"] = str(s_dir / "resolve.md")
        return _emit_dispatch(
            state_root,
            step_id="decompose",
            worktree=worktree,
            report_path=reports_dir / "decompose.md",
            repo_root=repo_root,
            stack_name=stack_name,
            phase="STACK_DECOMPOSITION",
            unattended=unattended,
            inputs=inputs,
            now=now,
        )

    eff_report = Path(report_path) if report_path else (reports_dir / "decompose.md")
    parsed = parse_worker_reply("decompose", worker_reply, report_path=eff_report)
    if parsed.get("transient"):
        attempt = _record_transient(reports_dir, "decompose", worker_reply)
        if attempt == 1:
            return _emit_dispatch(
                state_root,
                step_id="decompose",
                worktree=worktree,
                report_path=reports_dir / "decompose.md",
                repo_root=repo_root,
                stack_name=stack_name,
                phase="STACK_DECOMPOSITION",
                unattended=unattended,
                inputs={"requirements": str(s_dir / "requirements.md")},
                now=now,
            )
        stack["blocked"] = "decompose_transient"
        save_stack(state_root, stack_name, stack, now=now)
        return _blocked_action(
            "transient_retry_exhausted",
            message="decompose failed transiently twice.",
            verbs=["retry", "fix <direction>", "abandon"],
            stack_name=stack_name,
            phase="STACK_DECOMPOSITION",
            unattended=unattended,
        )

    _clear_transient(reports_dir, "decompose")
    if parsed.get("stopped"):
        stack["blocked"] = "decompose_stopped"
        save_stack(state_root, stack_name, stack, now=now)
        return _blocked_action(
            "worker_stopped",
            message=f"decompose returned STOPPED: {parsed.get('summary') or ''}",
            verbs=["retry", "fix <direction>", "abandon"],
            stack_name=stack_name,
            phase="STACK_DECOMPOSITION",
            unattended=unattended,
        )

    raw_layers = parsed.get("layers") or []
    seen: set[str] = set()
    invalid: list[str] = []
    structured: list[dict[str, Any]] = []
    for idx, lyr in enumerate(raw_layers):
        br = lyr["branch"]
        ok, err = _validate_proposed_branch(worktree, state_root, br, git)
        if not ok or br in seen:
            invalid.append(f"{br}: {err or 'duplicate branch'}")
        seen.add(br)
        structured.append(
            {
                "index": idx,
                "branch": br,
                "scope": lyr.get("scope", ""),
                "pr": None,
                "status": "PENDING",
            }
        )

    if invalid:
        return _ask_human(
            "Split",
            f"Proposed layer branches have conflicts/errors: {'; '.join(invalid)}. Narrow or abandon.",
            ["narrow <direction>", "abandon"],
            stack_name=stack_name,
            phase="STACK_DECOMPOSITION",
            unattended=unattended,
        )

    stack["layers"] = structured
    stack["phase"] = "WAITING_SPLIT_APPROVAL"
    stack = save_stack(state_root, stack_name, stack, now=now)
    return _route_waiting_split_approval(
        state_root,
        stack,
        worktree=worktree,
        repo_root=repo_root,
        human_reply=None,
        git=git,
        gh=gh,
        now=now,
    )


def _route_waiting_split_approval(
    state_root: Path,
    stack: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    human_reply: str | None,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    s_dir = stack_dir(state_root, stack_name)
    unattended = bool(stack.get("unattended"))

    if human_reply:
        m_narrow = _NARROW_RE.match(human_reply.strip())
        if m_narrow:
            direction = (m_narrow.group(1) or "").strip()
            if direction:
                append_line(s_dir / "requirements.md", f"\n## Split feedback\n{direction}")
            stack["phase"] = "STACK_DECOMPOSITION"
            stack["layers"] = []
            stack = save_stack(state_root, stack_name, stack, now=now)
            return _emit_dispatch(
                state_root,
                step_id="decompose",
                worktree=worktree,
                report_path=s_dir / "reports" / "decompose.md",
                repo_root=repo_root,
                stack_name=stack_name,
                phase="STACK_DECOMPOSITION",
                unattended=unattended,
                inputs={"requirements": str(s_dir / "requirements.md")},
                now=now,
            )

    approved = (human_reply is not None and human_reply.strip().lower() == "approve") or (
        human_reply is None and unattended
    )
    if not approved:
        return _ask_human(
            "Split",
            f"Approve {len(stack['layers'])}-layer split ({', '.join(l['branch'] for l in stack['layers'])})?",
            ["approve", "narrow <direction>", "attend", "abandon"],
            stack_name=stack_name,
            phase="WAITING_SPLIT_APPROVAL",
            unattended=unattended,
            layers=stack["layers"],
        )

    if human_reply is None and unattended:
        append_decision(
            s_dir / "decisions.md",
            touchpoint="Split",
            branch="-",
            reply="approve",
            ruling="auto-approved layer split in unattended mode",
            reason="all layer branch names valid and conflict-free",
            cost_if_wrong="can re-plan or abandon any layer",
            now=now,
        )

    return _activate_layer(
        state_root,
        stack,
        0,
        worktree=worktree,
        repo_root=repo_root,
        git=git,
        gh=gh,
        now=now,
    )


# ---------------------------------------------------------------------------
# Active-layer routing (PLANNING through RELEASE / BLOCKED)
# ---------------------------------------------------------------------------


def _dispatch_layer_plan(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    replan: bool = False,
    planning_redispatch: bool = False,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    s_dir = stack_dir(state_root, stack_name)
    b_dir = branch_dir(state_root, branch)
    inputs: dict[str, Any] = {"requirements": str(s_dir / "requirements.md")}
    if (s_dir / "resolve.md").is_file():
        inputs["stack_resolve"] = str(s_dir / "resolve.md")
    if (b_dir / "resolve.md").is_file():
        inputs["branch_resolve"] = str(b_dir / "resolve.md")
    if replan and (b_dir / "plan.md").is_file():
        inputs["prior_plan"] = str(b_dir / "plan.md")
    if (b_dir / "plan-feedback.md").is_file():
        inputs["plan_feedback"] = str(b_dir / "plan-feedback.md")
    if len(stack.get("layers", [])) > 1:
        inputs["layer_scopes"] = "; ".join(
            f"{'* ' if lyr['branch'] == branch else ''}{lyr['branch']}: {lyr.get('scope', '')}"
            for lyr in stack["layers"]
        )
    return _emit_dispatch(
        state_root,
        step_id="plan",
        worktree=worktree,
        report_path=b_dir / "reports" / "plan.md",
        repo_root=repo_root,
        stack_name=stack_name,
        branch=branch,
        phase="PLANNING",
        unattended=bool(stack.get("unattended")),
        inputs=inputs,
        options={
            "plan_path": str(b_dir / "plan.md"),
            "replan": replan,
            "planning_redispatch": planning_redispatch,
            "multi_layer": len(stack.get("layers", [])) > 1,
        },
        now=now,
    )


def _route_planning(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    step: str | None,
    report_path: str | Path | None,
    worker_reply: str | None,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    s_dir = stack_dir(state_root, stack_name)
    b_dir = branch_dir(state_root, branch)
    reports_dir = b_dir / "reports"

    if worker_reply is None:
        return _dispatch_layer_plan(
            state_root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            replan=(b_dir / "plan-feedback.md").is_file(),
            now=now,
        )

    active_step = step or ("resolve" if report_path and "resolve" in Path(report_path).name else "plan")
    purpose = "plan" if active_step == "resolve" else None
    eff_report = Path(report_path) if report_path else None
    parsed = parse_worker_reply(
        active_step,
        worker_reply,
        report_path=eff_report,
        purpose=purpose,
        pre_branch=False,
    )

    if parsed.get("transient"):
        attempt = _record_transient(reports_dir, active_step, worker_reply)
        if attempt == 1:
            if active_step == "resolve":
                return _emit_dispatch(
                    state_root,
                    step_id="resolve",
                    worktree=worktree,
                    report_path=reports_dir / "resolve-plan.md",
                    repo_root=repo_root,
                    stack_name=stack_name,
                    branch=branch,
                    phase="PLANNING",
                    unattended=unattended,
                    inputs={
                        "requirements": str(s_dir / "requirements.md"),
                        "plan": str(b_dir / "plan.md"),
                        "source": str(b_dir / "plan.md"),
                        "item_kind": "plan",
                    },
                    purpose="plan",
                    now=now,
                )
            return _dispatch_layer_plan(
                state_root, stack, state, worktree=worktree, repo_root=repo_root, now=now
            )
        if active_step == "resolve":
            atomic_write_text(b_dir / ".vacuous-resolve", "1\n")
            state = transition_state(state, "WAITING_PLAN_APPROVAL", now=now)
            save_state(state_root, branch, state, now=now)
            return _route_waiting_plan_approval(
                state_root,
                stack,
                state,
                worktree=worktree,
                repo_root=repo_root,
                human_reply=None,
                now=now,
            )
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id=active_step,
            reason="transient_retry_exhausted",
            roadblock_detail="transient_retry_exhausted",
            message=f"{active_step} failed transiently twice.",
            verbs=["retry", "re-plan", "abandon"],
            unattended=unattended,
            now=now,
        )

    _clear_transient(reports_dir, active_step)

    if parsed.get("stopped"):
        if active_step == "resolve":
            atomic_write_text(b_dir / ".vacuous-resolve", "1\n")
            state = transition_state(state, "WAITING_PLAN_APPROVAL", now=now)
            save_state(state_root, branch, state, now=now)
            return _route_waiting_plan_approval(
                state_root,
                stack,
                state,
                worktree=worktree,
                repo_root=repo_root,
                human_reply=None,
                now=now,
            )
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id=active_step,
            reason="worker_stopped",
            roadblock_detail=f"stopped: {parsed.get('summary') or ''}",
            message=f"{active_step} returned STOPPED.",
            verbs=["retry", "re-plan", "abandon"],
            unattended=unattended,
            now=now,
        )

    if active_step == "plan":
        if parsed["open_items"] > 0:
            return _emit_dispatch(
                state_root,
                step_id="resolve",
                worktree=worktree,
                report_path=reports_dir / "resolve-plan.md",
                repo_root=repo_root,
                stack_name=stack_name,
                branch=branch,
                phase="PLANNING",
                unattended=unattended,
                inputs={
                    "requirements": str(s_dir / "requirements.md"),
                    "plan": str(b_dir / "plan.md"),
                    "source": str(b_dir / "plan.md"),
                    "item_kind": "plan",
                },
                purpose="plan",
                now=now,
            )
        state = transition_state(state, "WAITING_PLAN_APPROVAL", now=now)
        save_state(state_root, branch, state, now=now)
        return _route_waiting_plan_approval(
            state_root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            human_reply=None,
            now=now,
        )

    if active_step == "resolve":
        if eff_report and eff_report.is_file():
            shutil.copyfile(eff_report, b_dir / "resolve.md")
        if parsed.get("plan_changes", 0) > 0:
            loop_res = increment_loop_counter(
                state_root, counter="plan_redispatch", branch=branch, cap=1, now=now
            )
            if loop_res["ok"]:
                state = load_state(state_root, branch)
                return _dispatch_layer_plan(
                    state_root,
                    stack,
                    state,
                    worktree=worktree,
                    repo_root=repo_root,
                    planning_redispatch=True,
                    now=now,
                )
        state = load_state(state_root, branch)
        state = transition_state(state, "WAITING_PLAN_APPROVAL", now=now)
        save_state(state_root, branch, state, now=now)
        return _route_waiting_plan_approval(
            state_root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            human_reply=None,
            now=now,
        )

    raise ControlPlaneError(f"Unexpected PLANNING step: {active_step!r}")


def _route_waiting_plan_approval(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    human_reply: str | None,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    s_dir = stack_dir(state_root, stack_name)
    b_dir = branch_dir(state_root, branch)
    plan_path = b_dir / "plan.md"
    feedback_path = b_dir / "plan-feedback.md"

    if feedback_path.is_file() and _file_mtime(feedback_path) > _file_mtime(plan_path):
        state = transition_state(state, "PLANNING", now=now)
        save_state(state_root, branch, state, now=now)
        return _dispatch_layer_plan(
            state_root, stack, state, worktree=worktree, repo_root=repo_root, replan=True, now=now
        )

    if human_reply is not None and human_reply.strip():
        reply = human_reply.strip()
        if reply.lower() != "approve":
            atomic_write_text(feedback_path, reply + "\n")
            state = transition_state(state, "PLANNING", now=now)
            save_state(state_root, branch, state, now=now)
            return _dispatch_layer_plan(
                state_root, stack, state, worktree=worktree, repo_root=repo_root, replan=True, now=now
            )

    vacuous = (b_dir / ".vacuous-resolve").is_file()
    unrecommended = _has_unrecommended_needs_you(b_dir / "resolve.md")
    can_auto = unattended and not vacuous and not unrecommended

    approved = (human_reply is not None and human_reply.strip().lower() == "approve") or (
        human_reply is None and can_auto
    )
    if not approved:
        stop_reason = (
            "vacuous_resolve_failure"
            if vacuous
            else ("unrecommended_needs_you" if unrecommended else "plan_approval_required")
        )
        return _ask_human(
            "Gate 1",
            f"Review and approve plan at {plan_path}.",
            ["approve", "<feedback>", "attend", "abandon"],
            stack_name=stack_name,
            branch=branch,
            phase="WAITING_PLAN_APPROVAL",
            unattended=unattended,
            plan_path=str(plan_path),
            stop_reason=stop_reason,
        )

    if human_reply is None and can_auto:
        append_decision(
            s_dir / "decisions.md",
            touchpoint="Gate 1",
            branch=branch,
            reply="approve",
            ruling="auto-approved plan in unattended mode",
            reason="plan ready with no vacuous resolve failure or unrecommended Needs you items",
            cost_if_wrong="changes can be revised at Gate 2 or via re-plan",
            now=now,
        )

    if feedback_path.is_file():
        feedback_path.unlink()
    if (b_dir / ".vacuous-resolve").is_file():
        (b_dir / ".vacuous-resolve").unlink()

    state = transition_state(
        state,
        "IMPLEMENTING",
        pass_name="plan",
        gate_1=True,
        now=now,
    )
    save_state(state_root, branch, state, now=now)
    return _dispatch_committing_step(
        state_root,
        stack,
        state,
        "A1",
        worktree=worktree,
        repo_root=repo_root,
        now=now,
    )


def _dispatch_committing_step(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    step_id: str,
    *,
    worktree: str | Path,
    repo_root: str | Path,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    s_dir = stack_dir(state_root, stack_name)
    b_dir = branch_dir(state_root, branch)
    inputs: dict[str, Any] = {
        "plan": str(b_dir / "plan.md"),
        "requirements": str(s_dir / "requirements.md"),
    }
    if (s_dir / "resolve.md").is_file():
        inputs["stack_resolve"] = str(s_dir / "resolve.md")
    if (b_dir / "resolve.md").is_file():
        inputs["branch_resolve"] = str(b_dir / "resolve.md")
    if step_id in ("A1-fix", "A1f") and (b_dir / "fix-input.md").is_file():
        inputs["fix_input"] = str(b_dir / "fix-input.md")
    return _emit_dispatch(
        state_root,
        step_id=step_id,
        worktree=worktree,
        report_path=b_dir / "reports" / f"{step_id}.md",
        repo_root=repo_root,
        stack_name=stack_name,
        branch=branch,
        phase="IMPLEMENTING",
        unattended=bool(stack.get("unattended")),
        inputs=inputs,
        options={
            "base_sha": state["git_anchor"]["base_sha"],
            "handover_path": str(b_dir / "handover.md"),
        },
        now=now,
    )


def _dispatch_review_b(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    fix_diff: bool = False,
    fix_base: str | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    s_dir = stack_dir(state_root, stack_name)
    b_dir = branch_dir(state_root, branch)
    inputs: dict[str, Any] = {
        "requirements": str(s_dir / "requirements.md"),
        "plan": str(b_dir / "plan.md"),
        "handover": str(b_dir / "handover.md"),
    }
    if (s_dir / "resolve.md").is_file():
        inputs["stack_resolve"] = str(s_dir / "resolve.md")
    if (b_dir / "resolve.md").is_file():
        inputs["branch_resolve"] = str(b_dir / "resolve.md")
    if (b_dir / "review.md").is_file():
        inputs["review"] = str(b_dir / "review.md")
    if fix_diff and fix_base:
        inputs["fix_base"] = fix_base
    return _emit_dispatch(
        state_root,
        step_id="B",
        worktree=worktree,
        report_path=b_dir / "reports" / "B.md",
        repo_root=repo_root,
        stack_name=stack_name,
        branch=branch,
        phase="AUDITING",
        unattended=bool(stack.get("unattended")),
        inputs=inputs,
        options={
            "target": state["git_anchor"]["target_branch"],
            "base_sha": state["git_anchor"]["base_sha"],
            "fix_diff": fix_diff,
            "fix_base": fix_base,
        },
        fix_diff=fix_diff,
        now=now,
    )


def _counted_implementing_failure(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    failed_step: str,
    reason: str,
    details: str,
    worktree: str | Path,
    repo_root: str | Path,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    b_dir = branch_dir(state_root, branch)
    new_count = state["retries"]["count"] + 1
    max_allowed = state["retries"]["max_allowed"]
    _append_roadblock(b_dir / "roadblocks.md", failed_step, reason, now=now)

    if new_count >= max_allowed:
        state = transition_state(state, "BLOCKED", increment_retries=True, now=now)
        save_state(state_root, branch, state, now=now)
        return _blocked_action(
            "retry_cap_reached",
            message=f"{failed_step} reached retry cap ({new_count}/{max_allowed}): {reason}",
            verbs=["retry", "adopt", "fix <direction>", "re-plan", "abandon"],
            stack_name=stack_name,
            branch=branch,
            phase="BLOCKED",
            unattended=unattended,
            failure_reason=reason,
        )

    next_pass = "short" if state["lifecycle"]["pass"] == "short" else "fix"
    next_step = PASS_TO_STEP[next_pass]
    _write_fix_input(
        b_dir / "fix-input.md",
        step_id=failed_step,
        source=reason,
        details=details,
    )
    state = transition_state(
        state,
        "IMPLEMENTING",
        pass_name=next_pass,
        increment_retries=True,
        now=now,
    )
    save_state(state_root, branch, state, now=now)
    return _dispatch_committing_step(
        state_root,
        stack,
        state,
        next_step,
        worktree=worktree,
        repo_root=repo_root,
        now=now,
    )


def _route_implementing(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    step: str | None,
    report_path: str | Path | None,
    worker_reply: str | None,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    b_dir = branch_dir(state_root, branch)
    reports_dir = b_dir / "reports"
    cur_pass = state["lifecycle"]["pass"]
    expected_step = PASS_TO_STEP[cur_pass]

    if worker_reply is None:
        drift = drift_check(
            state_root,
            stack_name,
            worktree=worktree,
            skip_base_check=_is_review_round_rebase_skip(state, b_dir),
            git_runner=git,
            now=now,
        )
        if drift["status"] == "HALT":
            return _halt(
                drift.get("reason", "drift_halt"),
                message=f"Drift check failed: {drift.get('reason')}",
                stack_name=stack_name,
                branch=branch,
                phase="IMPLEMENTING",
                unattended=unattended,
                detail=drift,
            )
        if drift["status"] == "NEEDS_REBASE":
            return _halt(
                "needs_rebase",
                message=f"Target branch {drift['target_branch']} advanced; rebase required before continuing.",
                stack_name=stack_name,
                branch=branch,
                phase="IMPLEMENTING",
                unattended=unattended,
                detail=drift,
            )
        state = load_state(state_root, branch)
        if cur_pass == "short":
            base_sha = state["git_anchor"]["base_sha"]
            head_sha = _git_head(worktree, git)
            if not _is_ancestor(worktree, base_sha, head_sha, git):
                state = transition_state(state, "IMPLEMENTING", pass_name="verify", now=now)
                save_state(state_root, branch, state, now=now)
                expected_step = "A1-verify"
        return _dispatch_committing_step(
            state_root, stack, state, expected_step, worktree=worktree, repo_root=repo_root, now=now
        )

    active_step = normalize_step_id(step) or expected_step
    eff_report = Path(report_path) if report_path else None
    parsed = parse_worker_reply(active_step, worker_reply, report_path=eff_report)

    if parsed.get("transient"):
        attempt = _record_transient(reports_dir, active_step, worker_reply)
        if attempt == 1:
            return _dispatch_committing_step(
                state_root, stack, state, active_step, worktree=worktree, repo_root=repo_root, now=now
            )
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id=active_step,
            reason="transient_retry_exhausted",
            roadblock_detail="transient_retry_exhausted",
            message=f"{active_step} failed transiently twice.",
            verbs=["retry", "adopt", "re-plan", "abandon"],
            unattended=unattended,
            now=now,
        )

    _clear_transient(reports_dir, active_step)

    if parsed.get("stopped"):
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id=active_step,
            reason="worker_stopped",
            roadblock_detail=f"stopped: {parsed.get('summary') or ''}",
            message=f"{active_step} returned STOPPED: {parsed.get('summary') or ''}",
            verbs=["retry", "adopt", "fix <direction>", "re-plan", "abandon"],
            unattended=unattended,
            now=now,
        )

    if parsed["result"] == "FAIL-IN-SCOPE":
        return _counted_implementing_failure(
            state_root,
            stack,
            state,
            failed_step=active_step,
            reason=f"FAIL-IN-SCOPE: {parsed.get('summary') or 'in-scope failure'}",
            details=parsed.get("summary") or "Fix the in-scope verification failure.",
            worktree=worktree,
            repo_root=repo_root,
            now=now,
        )

    # DONE or FAIL-UNRELATED -> deterministic post-A1 check
    prev_tip = state["git_anchor"]["branch_tip_sha"]
    post = check_post_a1(
        worktree,
        expected_branch=branch,
        base_sha=state["git_anchor"]["base_sha"],
        prev_tip_sha=prev_tip,
        handover_path=b_dir / "handover.md",
        unattended=unattended,
        report_path=eff_report,
        git_runner=git,
    )

    if post["status"] == "HALT":
        return _halt(
            post.get("reason", "post_a1_halt"),
            message=f"Post-{active_step} check halted: {post.get('reason')}",
            stack_name=stack_name,
            branch=branch,
            phase="IMPLEMENTING",
            unattended=unattended,
            detail=post,
        )

    if post["status"] == "BLOCKED":
        state = transition_state(state, "BLOCKED", now=now)
        save_state(state_root, branch, state, now=now)
        _append_roadblock(
            b_dir / "roadblocks.md",
            active_step,
            f"unattended_not_run: {', '.join(post.get('not_run', []))}",
            now=now,
        )
        return _blocked_action(
            "unattended_not_run",
            message=f"Unattended run blocked on unverified Not run checks: {', '.join(post.get('not_run', []))}",
            verbs=["retry", "adopt", "attend", "abandon"],
            stack_name=stack_name,
            branch=branch,
            phase="BLOCKED",
            unattended=unattended,
            not_run=post.get("not_run", []),
        )

    if post["status"] == "FIX_NEEDED":
        reason = post.get("reason", "handover_check_failed")
        return _counted_implementing_failure(
            state_root,
            stack,
            state,
            failed_step=active_step,
            reason=f"deterministic_check: {reason}",
            details=f"Post-{active_step} deterministic check failed ({reason}). Refresh handover.md with current Branch tip and verification results.",
            worktree=worktree,
            repo_root=repo_root,
            now=now,
        )

    if parsed["result"] == "FAIL-UNRELATED":
        _append_roadblock(
            b_dir / "roadblocks.md",
            active_step,
            f"FAIL-UNRELATED: {parsed.get('summary') or 'reproduced at base_sha'}",
            now=now,
        )

    head_sha = post["head_sha"]
    use_fix_diff = (
        cur_pass == "short"
        and prev_tip != head_sha
        and _is_ancestor(worktree, prev_tip, head_sha, git)
    )
    if use_fix_diff:
        atomic_write_text(b_dir / ".fix-base", prev_tip + "\n")
    elif (b_dir / ".fix-base").is_file():
        (b_dir / ".fix-base").unlink()

    state = transition_state(
        state,
        "AUDITING",
        branch_tip_sha=head_sha,
        now=now,
    )
    save_state(state_root, branch, state, now=now)
    return _dispatch_review_b(
        state_root,
        stack,
        state,
        worktree=worktree,
        repo_root=repo_root,
        fix_diff=use_fix_diff,
        fix_base=prev_tip if use_fix_diff else None,
        now=now,
    )


def _dispatch_draft(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    redraft: bool = False,
    feedback: str | None = None,
    include_review: bool = False,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    b_dir = branch_dir(state_root, branch)
    inputs: dict[str, Any] = {
        "handover": str(b_dir / "handover.md"),
        "target": state["git_anchor"]["target_branch"],
        "base_sha": state["git_anchor"]["base_sha"],
    }
    if include_review and (b_dir / "review.md").is_file():
        inputs["review"] = str(b_dir / "review.md")
    if redraft and (b_dir / "pr-draft.md").is_file():
        inputs["pr_draft"] = str(b_dir / "pr-draft.md")
    if feedback:
        inputs["feedback"] = feedback
    return _emit_dispatch(
        state_root,
        step_id="draft",
        worktree=worktree,
        report_path=b_dir / "reports" / "draft.md",
        repo_root=repo_root,
        stack_name=stack_name,
        branch=branch,
        phase=state["lifecycle"]["phase"],
        unattended=bool(stack.get("unattended")),
        inputs=inputs,
        options={
            "target": state["git_anchor"]["target_branch"],
            "base_sha": state["git_anchor"]["base_sha"],
            "pr_draft_path": str(b_dir / "pr-draft.md"),
            "redraft": redraft,
        },
        now=now,
    )


def _route_auditing(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    report_path: str | Path | None,
    worker_reply: str | None,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    b_dir = branch_dir(state_root, branch)
    reports_dir = b_dir / "reports"
    fix_base_file = b_dir / ".fix-base"
    fix_base = fix_base_file.read_text(encoding="utf-8").strip() if fix_base_file.is_file() else None
    fix_diff = bool(fix_base)

    if worker_reply is None:
        drift = drift_check(
            state_root,
            stack_name,
            worktree=worktree,
            skip_base_check=_is_review_round_rebase_skip(state, b_dir),
            git_runner=git,
            now=now,
        )
        if drift["status"] != "OK":
            return _halt(
                drift.get("reason", "drift_halt"),
                message=f"Drift check failed in AUDITING: {drift.get('reason')}",
                stack_name=stack_name,
                branch=branch,
                phase="AUDITING",
                unattended=unattended,
                detail=drift,
            )
        return _dispatch_review_b(
            state_root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            fix_diff=fix_diff,
            fix_base=fix_base,
            now=now,
        )

    post = check_non_committing_post_step(
        worktree,
        expected_head_sha=state["git_anchor"]["branch_tip_sha"],
        expected_branch=branch,
        git_runner=git,
    )
    if post["status"] == "HALT":
        return _halt(
            post.get("reason", "non_committing_halt"),
            message=f"Post-B invariant failed: {post.get('reason')}",
            stack_name=stack_name,
            branch=branch,
            phase="AUDITING",
            unattended=unattended,
            detail=post,
        )

    eff_report = Path(report_path) if report_path else None
    parsed = parse_worker_reply("B", worker_reply, report_path=eff_report, fix_diff=fix_diff)
    if parsed.get("transient"):
        attempt = _record_transient(reports_dir, "B", worker_reply)
        if attempt == 1:
            return _dispatch_review_b(
                state_root,
                stack,
                state,
                worktree=worktree,
                repo_root=repo_root,
                fix_diff=fix_diff,
                fix_base=fix_base,
                now=now,
            )
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id="B",
            reason="transient_retry_exhausted",
            roadblock_detail="transient_retry_exhausted",
            message="B failed transiently twice.",
            verbs=["retry", "adopt", "abandon"],
            unattended=unattended,
            now=now,
        )

    _clear_transient(reports_dir, "B")
    if parsed.get("stopped"):
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id="B",
            reason="worker_stopped",
            roadblock_detail=f"stopped: {parsed.get('summary') or ''}",
            message=f"B returned STOPPED: {parsed.get('summary') or ''}",
            verbs=["retry", "adopt", "abandon"],
            unattended=unattended,
            now=now,
        )

    verdict = parsed["result"]
    findings: dict[int, dict[str, Any]] = parsed.get("findings") or {}
    items: dict[int, dict[str, Any]] = parsed.get("items") or {}
    review_path = b_dir / "review.md"
    review_text = (
        eff_report.read_text(encoding="utf-8")
        if eff_report and eff_report.is_file()
        else worker_reply
    )
    if findings:
        atomic_write_text(review_path, review_text.rstrip("\n") + "\n")
    elif review_path.is_file():
        review_path.unlink()

    head_sha = post["head_sha"]

    if verdict == "APPROVE":
        non_blocking = extract_non_blocking_findings(review_text) if findings else []
        if non_blocking and (b_dir / "handover.md").is_file():
            append_non_blocking_to_handover(b_dir / "handover.md", review_text)
        state = transition_state(
            state,
            "WAITING_RELEASE_APPROVAL",
            approved_sha=head_sha,
            last_verdict="APPROVE",
            now=now,
        )
        save_state(state_root, branch, state, now=now)
        return _dispatch_draft(
            state_root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            include_review=bool(non_blocking),
            now=now,
        )

    # REQUEST CHANGES: auto-fix ONLY eligible blocking (Critical/Important) findings
    blocking_nums = sorted(
        num for num, f in findings.items() if f["severity"] in ("Critical", "Important")
    )
    all_eligible = bool(blocking_nums)
    if fix_diff and parsed.get("new_blocking") != len(blocking_nums):
        all_eligible = False
    for num in blocking_nums:
        f = findings[num]
        it = items.get(num)
        if (
            f["status"] != "New"
            or it is None
            or it["action"] != "fix"
            or it["tier"] != "small"
            or it["resolution"] != "settled"
        ):
            all_eligible = False
            break

    if all_eligible:
        new_count = state["retries"]["count"] + 1
        max_allowed = state["retries"]["max_allowed"]
        if new_count >= max_allowed:
            state = transition_state(
                state,
                "BLOCKED",
                increment_retries=True,
                last_verdict="REQUEST CHANGES",
                now=now,
            )
            save_state(state_root, branch, state, now=now)
            _append_roadblock(b_dir / "roadblocks.md", "B", "review_retry_cap_reached", now=now)
            return _blocked_action(
                "retry_cap_reached",
                message=f"Review fix loop reached retry cap ({new_count}/{max_allowed}).",
                verbs=["retry", "adopt", "fix <items>", "re-plan", "abandon"],
                stack_name=stack_name,
                branch=branch,
                phase="BLOCKED",
                unattended=unattended,
            )
        _write_fix_input(
            b_dir / "fix-input.md",
            step_id="B",
            source=review_text,
            selected=blocking_nums,
            details="Fix only the selected blocking findings from B review.",
        )
        state = transition_state(
            state,
            "IMPLEMENTING",
            pass_name="short",
            increment_retries=True,
            last_verdict="REQUEST CHANGES",
            now=now,
        )
        save_state(state_root, branch, state, now=now)
        return _dispatch_committing_step(
            state_root, stack, state, "A1f", worktree=worktree, repo_root=repo_root, now=now
        )

    # Leave for Gate 2
    state = transition_state(
        state,
        "WAITING_RELEASE_APPROVAL",
        approved_sha=head_sha,
        last_verdict="REQUEST CHANGES",
        now=now,
    )
    save_state(state_root, branch, state, now=now)
    return _dispatch_draft(
        state_root,
        stack,
        state,
        worktree=worktree,
        repo_root=repo_root,
        include_review=True,
        now=now,
    )


# ---------------------------------------------------------------------------
# Gate 2, Draft lint, Restack + upper-check, and RELEASE handoff
# ---------------------------------------------------------------------------


def _stack_pr_numbers(
    stack: dict[str, Any],
    target: str,
    live_pr_states: dict[str, dict[str, Any]] | None,
) -> tuple[list[int], int | None]:
    """Return unmerged PR numbers bottom to top and the target layer's PR, or ([], None) if any is missing."""
    active_idx = stack["active_layer_index"]
    numbers: list[int] = []
    parent_pr: int | None = None
    for i, layer in enumerate(stack["layers"]):
        if (live_pr_states or {}).get(layer["branch"], {}).get("state") in ("MERGED", "CLOSED"):
            continue
        pr = layer.get("pr")
        if pr is None:
            if i < active_idx:
                return [], None
            continue
        numbers.append(pr)
        if layer["branch"] == target:
            parent_pr = pr
    return (numbers, parent_pr) if parent_pr is not None else ([], None)


def _build_release_action(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    leases: dict[str, str] | None = None,
    upper_prs: dict[str, int] | None = None,
    live_pr_states: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    target = state["git_anchor"]["target_branch"]
    approved_sha = state["artifacts"]["approved_sha"]
    b_dir = branch_dir(state_root, branch)
    draft_file = b_dir / "pr-draft.md"
    unattended = bool(stack.get("unattended"))
    layer_branches = {lyr["branch"] for lyr in stack.get("layers", [])}
    target_is_layer = target in layer_branches
    skip_text_check = _has_pushed_roadblock(b_dir / "roadblocks.md")

    cmd: list[str] = [
        "python3",
        str(CTL_SCRIPT),
        "--state-root",
        str(state_root),
        "--worktree",
        str(worktree),
        "release",
        "run",
        "--branch",
        branch,
        "--target",
        target,
        "--approved-sha",
        approved_sha,
        "--draft-file",
        str(draft_file),
        "--trunk",
        stack["trunk"],
        "--stack",
        stack_name,
        "--unattended" if unattended else "--attended",
    ]
    unmerged_prs: list[int] | None = None
    parent_pr: int | None = None
    if target_is_layer:
        cmd.append("--target-is-layer")
        unmerged_prs, parent_pr = _stack_pr_numbers(stack, target, live_pr_states)
        for num in unmerged_prs:
            cmd.extend(["--unmerged-pr", str(num)])
        if parent_pr is not None:
            cmd.extend(["--parent-pr", str(parent_pr)])
    if leases:
        cmd.extend(["--leases-json", json.dumps(leases, sort_keys=True)])
    if upper_prs:
        cmd.extend(["--upper-prs-json", json.dumps(upper_prs, sort_keys=True)])
    if skip_text_check:
        cmd.append("--skip-text-check")

    return _action(
        "RELEASE",
        stack_name=stack_name,
        branch=branch,
        phase="WAITING_RELEASE_APPROVAL",
        unattended=unattended,
        command=cmd,
        release_args={
            "branch": branch,
            "target": target,
            "approved_sha": approved_sha,
            "draft_file": str(draft_file),
            "trunk": stack["trunk"],
            "stack": stack_name,
            "target_is_layer": target_is_layer,
            "unattended": unattended,
            "leases": leases,
            "upper_prs": upper_prs,
            "unmerged_prs": unmerged_prs,
            "parent_pr": parent_pr,
            "skip_text_check": skip_text_check,
        },
    )


def _prepare_release(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    live_pr_states: dict[str, dict[str, Any]] | None = None,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    s_dir = stack_dir(state_root, stack_name)
    layers = stack.get("layers", [])
    active_idx = stack.get("active_layer_index")

    open_upper: list[dict[str, Any]] = []
    if isinstance(active_idx, int) and 0 <= active_idx < len(layers):
        for upper in layers[active_idx + 1 :]:
            if upper.get("status") == "RELEASED" and upper.get("pr") is not None:
                open_upper.append(upper)

    pending_path = s_dir / "restack-pending.json"
    if open_upper and not pending_path.is_file():
        upper_branches = [u["branch"] for u in open_upper]
        snap = resolve_snapshot_path(worktree, None, state_root=state_root, stack_name=stack_name)
        old_base = state["git_anchor"]["base_sha"]
        rs = restack_layers(
            worktree,
            upper_branches,
            stack["trunk"],
            base_layer=branch,
            old_base_sha=old_base,
            approved_sha=state["artifacts"]["approved_sha"],
            snapshot_path=snap,
            state_root=state_root,
            stack_name=stack_name,
            git_runner=git,
            now=now,
        )
        if rs["status"] != "OK":
            return _halt(
                rs.get("reason", "restack_failed"),
                message=rs.get("error", "Restack failed"),
                stack_name=stack_name,
                branch=branch,
                phase="WAITING_RELEASE_APPROVAL",
                unattended=bool(stack.get("unattended")),
                detail=rs,
            )
        upper_prs = {u["branch"]: int(u["pr"]) for u in open_upper}
        pending = {
            "base_branch": branch,
            "approved_sha": state["artifacts"]["approved_sha"],
            "snapshot_path": rs["snapshot_path"],
            "leases": rs["leases"],
            "upper_prs": upper_prs,
            "upper_branches": upper_branches,
            "remaining": list(upper_branches),
        }
        atomic_write_json(pending_path, pending)

        first = upper_branches[0]
        return _emit_dispatch(
            state_root,
            step_id="upper-check",
            worktree=worktree,
            report_path=branch_dir(state_root, first) / "reports" / "upper-check.md",
            repo_root=repo_root,
            stack_name=stack_name,
            branch=first,
            phase="WAITING_RELEASE_APPROVAL",
            unattended=bool(stack.get("unattended")),
            options={"upper_branch": first},
            now=now,
        )

    leases: dict[str, str] | None = None
    upper_prs_map: dict[str, int] | None = None
    if pending_path.is_file():
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        if pending.get("remaining"):
            nxt = pending["remaining"][0]
            return _emit_dispatch(
                state_root,
                step_id="upper-check",
                worktree=worktree,
                report_path=branch_dir(state_root, nxt) / "reports" / "upper-check.md",
                repo_root=repo_root,
                stack_name=stack_name,
                branch=nxt,
                phase="WAITING_RELEASE_APPROVAL",
                unattended=bool(stack.get("unattended")),
                options={"upper_branch": nxt},
                now=now,
            )
        leases = pending.get("leases")
        upper_prs_map = pending.get("upper_prs")

    return _build_release_action(
        state_root,
        stack,
        state,
        worktree=worktree,
        leases=leases,
        upper_prs=upper_prs_map,
        live_pr_states=live_pr_states,
    )


def _handle_upper_check_reply(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    upper_branch: str | None,
    report_path: str | Path | None,
    worker_reply: str,
    live_pr_states: dict[str, dict[str, Any]] | None = None,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    s_dir = stack_dir(state_root, stack_name)
    pending_path = s_dir / "restack-pending.json"
    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    snap = pending["snapshot_path"]
    if upper_branch and upper_branch in pending["upper_branches"]:
        target_ub = upper_branch
    else:
        target_ub = pending["remaining"][0] if pending["remaining"] else pending["upper_branches"][0]
    reports_dir = branch_dir(state_root, target_ub) / "reports"

    eff_report = Path(report_path) if report_path else None
    parsed = parse_worker_reply("upper-check", worker_reply, report_path=eff_report)

    def _rollback_and_halt(reason: str, msg: str) -> dict[str, Any]:
        rollback_refs(worktree, snap, git_runner=git)
        if pending_path.is_file():
            pending_path.unlink()
        return _halt(
            reason,
            message=msg,
            stack_name=stack_name,
            branch=branch,
            phase="WAITING_RELEASE_APPROVAL",
            unattended=unattended,
            upper_branch=target_ub,
            rolled_back=True,
        )

    if parsed.get("transient"):
        attempt = _record_transient(reports_dir, "upper-check", worker_reply)
        if attempt == 1:
            return _emit_dispatch(
                state_root,
                step_id="upper-check",
                worktree=worktree,
                report_path=reports_dir / "upper-check.md",
                repo_root=repo_root,
                stack_name=stack_name,
                branch=target_ub,
                phase="WAITING_RELEASE_APPROVAL",
                unattended=unattended,
                options={"upper_branch": target_ub},
                now=now,
            )
        return _rollback_and_halt("upper_check_transient", f"upper-check on {target_ub} failed transiently twice")

    _clear_transient(reports_dir, "upper-check")

    if parsed.get("stopped") or parsed["result"] == "FAIL-IN-SCOPE":
        return _rollback_and_halt(
            "upper_check_failed",
            f"upper-check on {target_ub} returned {parsed.get('result')}",
        )

    if unattended and parsed.get("not_run"):
        return _rollback_and_halt(
            "upper_check_unattended_not_run",
            f"upper-check on {target_ub} had unverified Not run entries in unattended mode",
        )

    if target_ub in pending["remaining"]:
        pending["remaining"].remove(target_ub)
        atomic_write_json(pending_path, pending)

    if pending["remaining"]:
        nxt = pending["remaining"][0]
        return _emit_dispatch(
            state_root,
            step_id="upper-check",
            worktree=worktree,
            report_path=branch_dir(state_root, nxt) / "reports" / "upper-check.md",
            repo_root=repo_root,
            stack_name=stack_name,
            branch=nxt,
            phase="WAITING_RELEASE_APPROVAL",
            unattended=unattended,
            options={"upper_branch": nxt},
            now=now,
        )

    return _build_release_action(
        state_root,
        stack,
        state,
        worktree=worktree,
        leases=pending.get("leases"),
        upper_prs=pending.get("upper_prs"),
        live_pr_states=live_pr_states,
    )


def _handle_draft_reply(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    report_path: str | Path | None,
    worker_reply: str,
    live_pr_states: dict[str, dict[str, Any]] | None = None,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    b_dir = branch_dir(state_root, branch)
    reports_dir = b_dir / "reports"
    draft_path = b_dir / "pr-draft.md"

    eff_report = Path(report_path) if report_path else None
    parsed = parse_worker_reply("draft", worker_reply, report_path=eff_report)
    if parsed.get("transient"):
        attempt = _record_transient(reports_dir, "draft", worker_reply)
        if attempt == 1:
            return _dispatch_draft(
                state_root, stack, state, worktree=worktree, repo_root=repo_root, now=now
            )
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id="draft",
            reason="transient_retry_exhausted",
            roadblock_detail="transient_retry_exhausted",
            message="draft failed transiently twice.",
            verbs=["retry", "abandon"],
            unattended=unattended,
            now=now,
        )

    _clear_transient(reports_dir, "draft")
    if parsed.get("stopped"):
        return _block_layer(
            state_root,
            stack_name=stack_name,
            branch=branch,
            state=state,
            step_id="draft",
            reason="worker_stopped",
            roadblock_detail=f"stopped: {parsed.get('summary') or ''}",
            message=f"draft returned STOPPED: {parsed.get('summary') or ''}",
            verbs=["retry", "abandon"],
            unattended=unattended,
            now=now,
        )

    if not draft_path.is_file():
        return _dispatch_draft(
            state_root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            redraft=True,
            feedback="pr-draft.md was not written.",
            now=now,
        )

    draft_text = draft_path.read_text(encoding="utf-8")
    env = parse_pr_draft(draft_text)
    lint_fail_marker = b_dir / ".draft-lint-failed"
    lint_stopped_marker = b_dir / ".draft-lint-stopped"

    if unattended:
        lint = lint_pr_draft(
            draft_text,
            approved_sha=state["artifacts"]["approved_sha"],
            check_body=True,
            handover_path=str(b_dir / "handover.md") if (b_dir / "handover.md").is_file() else None,
            worktree=worktree,
            base_sha=state["git_anchor"]["base_sha"],
            tip_sha=state["artifacts"]["approved_sha"],
            git_runner=git,
        )
        if not lint["passed"]:
            if not lint_fail_marker.is_file():
                atomic_write_text(lint_fail_marker, "\n".join(lint["failures"]) + "\n")
                return _dispatch_draft(
                    state_root,
                    stack,
                    state,
                    worktree=worktree,
                    repo_root=repo_root,
                    redraft=True,
                    feedback="Fix draft lint failures: " + "; ".join(lint["failures"]),
                    now=now,
                )
            atomic_write_text(lint_stopped_marker, "\n".join(lint["failures"]) + "\n")
            _append_roadblock(
                b_dir / "roadblocks.md",
                "draft",
                f"draft_lint_failed: {'; '.join(lint['failures'])}",
                now=now,
            )
            return _ask_human(
                "Gate 2",
                f"PR draft failed mechanical lint twice ({'; '.join(lint['failures'])}). Review at Gate 2.",
                ["approve", "redraft <feedback>", "fix <items>", "abandon"],
                stack_name=stack_name,
                branch=branch,
                phase="WAITING_RELEASE_APPROVAL",
                unattended=False,
                lint_failures=lint["failures"],
            )
        if lint_fail_marker.is_file():
            lint_fail_marker.unlink()
        if lint_stopped_marker.is_file():
            lint_stopped_marker.unlink()
    elif not env["envelope_ok"]:
        return _dispatch_draft(
            state_root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            redraft=True,
            feedback="Fix PR draft envelope: " + "; ".join(env["envelope_errors"]),
            now=now,
        )

    return _route_waiting_release_approval(
        state_root,
        stack,
        state,
        worktree=worktree,
        repo_root=repo_root,
        step=None,
        report_path=None,
        worker_reply=None,
        human_reply=None,
        live_pr_states=live_pr_states,
        git=git,
        now=now,
    )


def _route_waiting_release_approval(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    caller_branch: str | None = None,
    step: str | None,
    report_path: str | Path | None,
    worker_reply: str | None,
    human_reply: str | None,
    live_pr_states: dict[str, dict[str, Any]] | None = None,
    git: GitRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    s_dir = stack_dir(state_root, stack_name)
    b_dir = branch_dir(state_root, branch)
    approved_sha = state["artifacts"]["approved_sha"]

    if worker_reply is not None:
        inferred = step
        if inferred is None:
            if (s_dir / "restack-pending.json").is_file():
                inferred = "upper-check"
            elif (b_dir / "comments.md").is_file() and not (b_dir / "replies.md").is_file():
                inferred = "replies"
            else:
                inferred = "draft"
        if inferred == "upper-check":
            return _handle_upper_check_reply(
                state_root,
                stack,
                state,
                worktree=worktree,
                repo_root=repo_root,
                upper_branch=caller_branch,
                report_path=report_path,
                worker_reply=worker_reply,
                live_pr_states=live_pr_states,
                git=git,
                now=now,
            )
        if inferred == "draft":
            return _handle_draft_reply(
                state_root,
                stack,
                state,
                worktree=worktree,
                repo_root=repo_root,
                report_path=report_path,
                worker_reply=worker_reply,
                live_pr_states=live_pr_states,
                git=git,
                now=now,
            )
        if inferred == "replies":
            parsed = parse_worker_reply("replies", worker_reply, report_path=Path(report_path) if report_path else None)
            if parsed.get("transient") or parsed.get("stopped"):
                return _ask_human(
                    "Gate 2",
                    "Replies drafting did not complete; review and approve or retry.",
                    ["approve", "redraft <feedback>", "abandon"],
                    stack_name=stack_name,
                    branch=branch,
                    phase="WAITING_RELEASE_APPROVAL",
                    unattended=unattended,
                )

    head_sha = _git_head(worktree, git)
    if approved_sha and head_sha != approved_sha:
        state = transition_state(
            state,
            "IMPLEMENTING",
            pass_name="verify",
            branch_tip_sha=head_sha,
            now=now,
        )
        save_state(state_root, branch, state, now=now)
        return _dispatch_committing_step(
            state_root, stack, state, "A1-verify", worktree=worktree, repo_root=repo_root, now=now
        )

    draft_path = b_dir / "pr-draft.md"
    if not draft_path.is_file():
        return _dispatch_draft(
            state_root, stack, state, worktree=worktree, repo_root=repo_root, now=now
        )
    env = parse_pr_draft(draft_path.read_text(encoding="utf-8"))
    if not env["envelope_ok"] or (approved_sha and env["branch_tip"] != approved_sha):
        return _dispatch_draft(
            state_root, stack, state, worktree=worktree, repo_root=repo_root, now=now
        )

    comments_path = b_dir / "comments.md"
    replies_path = b_dir / "replies.md"
    if comments_path.is_file() and (
        not replies_path.is_file() or _file_mtime(comments_path) > _file_mtime(replies_path)
    ):
        return _emit_dispatch(
            state_root,
            step_id="replies",
            worktree=worktree,
            report_path=b_dir / "reports" / "replies.md",
            repo_root=repo_root,
            stack_name=stack_name,
            branch=branch,
            phase="WAITING_RELEASE_APPROVAL",
            unattended=unattended,
            inputs={"comments": str(comments_path), "handover": str(b_dir / "handover.md")},
            options={"replies_path": str(replies_path)},
            now=now,
        )

    if human_reply is not None and human_reply.strip():
        reply = human_reply.strip()
        m_redraft = _REDRAFT_RE.match(reply)
        if m_redraft:
            state = transition_state(state, "WAITING_RELEASE_APPROVAL", gate_2=False, now=now)
            save_state(state_root, branch, state, now=now)
            return _dispatch_draft(
                state_root,
                stack,
                state,
                worktree=worktree,
                repo_root=repo_root,
                redraft=True,
                feedback=(m_redraft.group(1) or "").strip(),
                now=now,
            )

        if reply.lower() != "approve":
            return _route_fix_feedback(
                state_root,
                stack,
                state,
                reply=reply,
                step_id="Gate 2",
                source_path=b_dir / "review.md",
                allow_short=True,
                reset_retries=False,
                gate_2=False,
                worktree=worktree,
                repo_root=repo_root,
                now=now,
            )

    lint_stopped_marker = b_dir / ".draft-lint-stopped"
    draft_lint_stopped = lint_stopped_marker.is_file()
    has_unresolved_blocking = state["artifacts"].get("last_verdict") == "REQUEST CHANGES"
    can_auto = unattended and not has_unresolved_blocking and not draft_lint_stopped
    approved = (human_reply is not None and human_reply.strip().lower() == "approve") or (
        human_reply is None and can_auto
    )

    if not approved:
        return _ask_human(
            "Gate 2",
            f"Review PR draft at {draft_path} and approve release.",
            ["approve", "redraft <feedback>", "fix <items>", "attend", "abandon"],
            stack_name=stack_name,
            branch=branch,
            phase="WAITING_RELEASE_APPROVAL",
            unattended=False if draft_lint_stopped else unattended,
            pr_draft_path=str(draft_path),
            last_verdict=state["artifacts"].get("last_verdict"),
        )

    if lint_stopped_marker.is_file():
        lint_stopped_marker.unlink()
    if (b_dir / ".draft-lint-failed").is_file():
        (b_dir / ".draft-lint-failed").unlink()

    if human_reply is None and can_auto:
        append_decision(
            s_dir / "decisions.md",
            touchpoint="Gate 2",
            branch=branch,
            reply="approve",
            ruling="auto-approved release in unattended mode (draft PR)",
            reason="B approved and PR draft passed mechanical lint",
            cost_if_wrong="PR is opened as a draft and can be edited or closed",
            now=now,
        )

    state = transition_state(state, "WAITING_RELEASE_APPROVAL", gate_2=True, now=now)
    save_state(state_root, branch, state, now=now)
    return _prepare_release(
        state_root,
        stack,
        state,
        worktree=worktree,
        repo_root=repo_root,
        live_pr_states=live_pr_states,
        git=git,
        now=now,
    )


def _handle_release_result(
    state_root: Path,
    stack: dict[str, Any],
    *,
    release_result: dict[str, Any],
    worktree: str | Path,
    repo_root: str | Path,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    unattended = bool(stack.get("unattended"))
    s_dir = stack_dir(state_root, stack_name)
    layers = stack.get("layers", [])
    active_idx = stack.get("active_layer_index")
    if not isinstance(active_idx, int) or not (0 <= active_idx < len(layers)):
        raise ControlPlaneError("Cannot ingest release_result without an active layer")
    layer = layers[active_idx]
    branch = layer["branch"]
    b_dir = branch_dir(state_root, branch)
    state = load_state(state_root, branch)
    res_status = str(release_result.get("status", "")).upper()

    pending_path = s_dir / "restack-pending.json"
    if pending_path.is_file():
        pending_path.unlink()

    if res_status in ("OK", "ALREADY_MERGED"):
        pr_num = release_result.get("pr_number")
        if isinstance(pr_num, int) and pr_num > 0:
            layer["pr"] = pr_num
        layer["status"] = "RELEASED"
        state = transition_state(state, "RELEASED", gate_2=True, now=now)
        save_state(state_root, branch, state, now=now)

        next_pending = next((i for i, lyr in enumerate(layers) if lyr.get("status") == "PENDING"), None)
        stack["active_layer_index"] = next_pending
        stack = save_stack(state_root, stack_name, stack, now=now)

        if next_pending is not None:
            return _activate_layer(
                state_root,
                stack,
                next_pending,
                worktree=worktree,
                repo_root=repo_root,
                git=git,
                gh=gh,
                now=now,
            )
        return _done_action(
            "all_layers_released",
            message=f"Layer {branch} released; all layers in stack {stack_name} are released.",
            stack_name=stack_name,
            branch=branch,
            phase="LAYERS",
            unattended=unattended,
            pr_number=layer.get("pr"),
            pr_url=release_result.get("url"),
        )

    if res_status == "PUSHED":
        _append_roadblock(b_dir / "roadblocks.md", "release", f"PUSHED: {release_result.get('error') or ''}", now=now)
        return _ask_human(
            "Release",
            f"Branch {branch} was pushed but PR creation/edit did not finish. Retry or open PR manually.",
            ["approve", "abandon"],
            stack_name=stack_name,
            branch=branch,
            phase="WAITING_RELEASE_APPROVAL",
            unattended=unattended,
            release_result=release_result,
        )

    _append_roadblock(b_dir / "roadblocks.md", "release", f"HALT: {release_result.get('reason') or ''}", now=now)
    return _halt(
        release_result.get("reason", "release_halted"),
        message=release_result.get("error", "Release halted"),
        stack_name=stack_name,
        branch=branch,
        phase="WAITING_RELEASE_APPROVAL",
        unattended=unattended,
        release_result=release_result,
    )


# ---------------------------------------------------------------------------
# BLOCKED, comments / reopen, and close-out
# ---------------------------------------------------------------------------


def _handle_reopen(
    state_root: Path,
    stack: dict[str, Any],
    layer_index: int,
    *,
    reopen_text: str | None,
    worktree: str | Path,
    repo_root: str | Path,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    unattended = bool(stack.get("unattended"))
    layer = stack["layers"][layer_index]
    branch = layer["branch"]
    pr_num = layer.get("pr")
    if not isinstance(pr_num, int) or pr_num <= 0:
        return _halt(
            "missing_pr_number",
            message=f"Cannot reopen {branch}: no PR number recorded.",
            stack_name=stack_name,
            branch=branch,
            phase="LAYERS",
            unattended=unattended,
        )

    fetched = fetch_comments(
        worktree,
        pr_num,
        state_root=state_root,
        branch=branch,
        reopen_text=reopen_text,
        gh_runner=gh,
    )
    if fetched["status"] == "HALT":
        return _halt(
            fetched.get("reason", "comments_fetch_failed"),
            message=fetched.get("error", "Failed to fetch PR comments"),
            stack_name=stack_name,
            branch=branch,
            phase="LAYERS",
            unattended=unattended,
            detail=fetched,
        )
    if fetched["status"] == "NO_COMMENTS":
        return _done_action(
            "no_unresolved_comments",
            message="No unresolved review comments found.",
            stack_name=stack_name,
            branch=branch,
            phase="LAYERS",
            unattended=unattended,
        )

    layer["status"] = "ACTIVE"
    stack["active_layer_index"] = layer_index
    stack = save_stack(state_root, stack_name, stack, now=now)

    b_dir = branch_dir(state_root, branch)
    state = load_state(state_root, branch)
    state = transition_state(state, "BLOCKED", gate_2=False, now=now)
    save_state(state_root, branch, state, now=now)

    drift = drift_check(
        state_root,
        stack_name,
        worktree=worktree,
        skip_base_check=True,
        git_runner=git,
        now=now,
    )
    if drift["status"] == "HALT":
        return _halt(
            drift.get("reason", "drift_halt"),
            message=f"Drift check failed on reopen: {drift.get('reason')}",
            stack_name=stack_name,
            branch=branch,
            phase="BLOCKED",
            unattended=unattended,
            detail=drift,
        )

    upper = [lyr["branch"] for lyr in stack["layers"][layer_index + 1 :] if lyr.get("status") == "RELEASED"]
    return _emit_dispatch(
        state_root,
        step_id="resolve",
        worktree=worktree,
        report_path=b_dir / "reports" / "triage.md",
        repo_root=repo_root,
        stack_name=stack_name,
        branch=branch,
        phase="BLOCKED",
        unattended=unattended,
        inputs={
            "comments": str(b_dir / "comments.md"),
            "plan": str(b_dir / "plan.md"),
            "upper_layers": upper,
            "item_kind": "triage",
        },
        purpose="triage",
        now=now,
    )


def _route_blocked(
    state_root: Path,
    stack: dict[str, Any],
    state: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    step: str | None,
    report_path: str | Path | None,
    worker_reply: str | None,
    human_reply: str | None,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    branch = state["git_anchor"]["branch"]
    unattended = bool(stack.get("unattended"))
    b_dir = branch_dir(state_root, branch)
    blocked_from = state["lifecycle"]["blocked_from"]

    if worker_reply is not None:
        inferred = step
        if inferred is None:
            if blocked_from == "RELEASED" and (b_dir / "comments.md").is_file():
                comments_text = (b_dir / "comments.md").read_text(encoding="utf-8")
                inferred = "replies" if "## Triage" in comments_text else "resolve"
            else:
                inferred = "resolve"
        if inferred == "resolve":
            eff_report = Path(report_path) if report_path else None
            parsed = parse_worker_reply("resolve", worker_reply, report_path=eff_report, purpose="triage")
            if parsed.get("transient") or parsed.get("stopped"):
                return _blocked_action(
                    "triage_failed",
                    message="Comment triage did not complete.",
                    verbs=["retry", "adopt", "abandon"],
                    stack_name=stack_name,
                    branch=branch,
                    phase="BLOCKED",
                    unattended=unattended,
                )
            triage_body = (
                eff_report.read_text(encoding="utf-8")
                if eff_report and eff_report.is_file()
                else worker_reply
            )
            comments_path = b_dir / "comments.md"
            existing = comments_path.read_text(encoding="utf-8").rstrip("\n") if comments_path.is_file() else ""
            atomic_write_text(comments_path, f"{existing}\n\n## Triage\n\n{triage_body.strip()}\n")
            return _ask_human(
                "Triage",
                f"Review comment triage appended to {comments_path}. Choose items to fix or `adopt`.",
                ["fix <items>", "adopt", "abandon"],
                stack_name=stack_name,
                branch=branch,
                phase="BLOCKED",
                unattended=unattended,
                items=parsed.get("items", {}),
            )
        if inferred == "replies":
            parsed = parse_worker_reply("replies", worker_reply, report_path=Path(report_path) if report_path else None)
            if not parsed.get("transient") and not parsed.get("stopped"):
                state = transition_state(state, "RELEASED", gate_2=True, now=now)
                save_state(state_root, branch, state, now=now)
                for lyr in stack["layers"]:
                    if lyr["branch"] == branch:
                        lyr["status"] = "RELEASED"
                next_pending = next((i for i, lyr in enumerate(stack["layers"]) if lyr.get("status") == "PENDING"), None)
                stack["active_layer_index"] = next_pending
                save_stack(state_root, stack_name, stack, now=now)
                return _done_action(
                    "comments_adopted",
                    message=f"Drafted replies at {b_dir / 'replies.md'} and returned {branch} to RELEASED.",
                    stack_name=stack_name,
                    branch=branch,
                    phase="RELEASED",
                    unattended=unattended,
                )

    if not human_reply or not human_reply.strip():
        return _blocked_action(
            "layer_blocked",
            message=f"Layer {branch} is BLOCKED (from {blocked_from}).",
            verbs=["retry", "adopt", "fix <direction>", "re-plan", "abandon"],
            stack_name=stack_name,
            branch=branch,
            phase="BLOCKED",
            unattended=unattended,
            blocked_from=blocked_from,
        )

    last_step, last_reason = _last_roadblock(b_dir / "roadblocks.md")
    if last_reason and "budget_exceeded" in last_reason:
        reset_budgets(state_root, stack_name, now=now)
        stack = load_stack(state_root, stack_name)

    reply = human_reply.strip()
    low = reply.lower()

    if low == "retry":
        if blocked_from == "RELEASED" and (b_dir / "comments.md").is_file():
            if "## Triage" not in (b_dir / "comments.md").read_text(encoding="utf-8"):
                return _emit_dispatch(
                    state_root,
                    step_id="resolve",
                    worktree=worktree,
                    report_path=b_dir / "reports" / "triage.md",
                    repo_root=repo_root,
                    stack_name=stack_name,
                    branch=branch,
                    phase="BLOCKED",
                    unattended=unattended,
                    inputs={"comments": str(b_dir / "comments.md"), "plan": str(b_dir / "plan.md"), "item_kind": "triage"},
                    purpose="triage",
                    now=now,
                )
        raw_target = normalize_step_id(last_step)
        if raw_target is None:
            if blocked_from == "PLANNING":
                target_step = "plan"
            elif blocked_from == "WAITING_RELEASE_APPROVAL":
                target_step = "draft"
            elif blocked_from == "AUDITING":
                target_step = "B"
            else:
                target_step = "A1"
        else:
            target_step = raw_target
        if target_step == "plan" or (
            blocked_from == "PLANNING" and not state["gates"]["gate_1_plan_approved"]
        ):
            state = transition_state(state, "PLANNING", pass_name="plan", reset_retries=True, now=now)
            save_state(state_root, branch, state, now=now)
            return _dispatch_layer_plan(
                state_root, stack, state, worktree=worktree, repo_root=repo_root, now=now
            )
        if target_step == "draft":
            state = transition_state(state, "WAITING_RELEASE_APPROVAL", reset_retries=True, now=now)
            save_state(state_root, branch, state, now=now)
            return _dispatch_draft(
                state_root, stack, state, worktree=worktree, repo_root=repo_root, now=now
            )
        if target_step == "B":
            state = transition_state(state, "AUDITING", reset_retries=True, now=now)
            save_state(state_root, branch, state, now=now)
            return _dispatch_review_b(
                state_root, stack, state, worktree=worktree, repo_root=repo_root, now=now
            )
        step_to_pass = {"A1": "plan", "A1-fix": "fix", "A1f": "short", "A1-verify": "verify"}
        target_pass = step_to_pass.get(target_step, "plan")
        state = transition_state(
            state,
            "IMPLEMENTING",
            pass_name=target_pass,
            gate_1=True,
            reset_retries=True,
            now=now,
        )
        save_state(state_root, branch, state, now=now)
        return _dispatch_committing_step(
            state_root,
            stack,
            state,
            PASS_TO_STEP[target_pass],
            worktree=worktree,
            repo_root=repo_root,
            now=now,
        )

    if low == "adopt":
        if blocked_from == "RELEASED" and (b_dir / "comments.md").is_file():
            return _emit_dispatch(
                state_root,
                step_id="replies",
                worktree=worktree,
                report_path=b_dir / "reports" / "replies.md",
                repo_root=repo_root,
                stack_name=stack_name,
                branch=branch,
                phase="BLOCKED",
                unattended=unattended,
                inputs={"comments": str(b_dir / "comments.md"), "handover": str(b_dir / "handover.md")},
                options={"replies_path": str(b_dir / "replies.md")},
                now=now,
            )
        state = transition_state(
            state,
            "IMPLEMENTING",
            pass_name="verify",
            gate_1=True,
            reset_retries=True,
            now=now,
        )
        save_state(state_root, branch, state, now=now)
        return _dispatch_committing_step(
            state_root, stack, state, "A1-verify", worktree=worktree, repo_root=repo_root, now=now
        )

    if low == "re-plan":
        state = transition_state(state, "PLANNING", reset_retries=True, now=now)
        save_state(state_root, branch, state, now=now)
        return _dispatch_layer_plan(
            state_root, stack, state, worktree=worktree, repo_root=repo_root, replan=True, now=now
        )

    # fix ...
    source_path = b_dir / "comments.md" if (b_dir / "comments.md").is_file() else (b_dir / "review.md")
    return _route_fix_feedback(
        state_root,
        stack,
        state,
        reply=reply,
        step_id="BLOCKED",
        source_path=source_path,
        allow_short=bool(state["gates"]["gate_1_plan_approved"]),
        reset_retries=True,
        gate_2=None,
        worktree=worktree,
        repo_root=repo_root,
        now=now,
    )


def _inventory_items(text: str) -> dict[str, str]:
    """Map each `## C<n>` heading to its kind, or "" when the kind is absent, unreadable, or contradictory."""
    items: dict[str, str] = {}
    # Fences are not skipped: a nested one would hide the item after it, and a quoted heading only adds an extra item.
    for number, kind in _INVENTORY_ITEM_RE.findall(text):
        item = f"C{number}"
        items[item] = kind if items.get(item, kind) == kind else ""
    return items


def _ask_close_out(
    state_root: Path,
    stack: dict[str, Any],
    message: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    s_dir = stack_dir(state_root, stack["stack_name"])
    inventory = s_dir / "inventory.md"
    page = s_dir / "close-out.md"
    if message is None:
        review = page if page.is_file() else inventory
        message = f"Review close-out at {review}. Reply `approve`, `approve C1 ...`, or `skip` to archive."
    return _ask_human(
        "Close-out",
        message,
        ["approve", "approve <C1...>", "skip", "abandon"],
        stack_name=stack["stack_name"],
        phase="WAITING_CLOSE_OUT_APPROVAL",
        unattended=bool(stack.get("unattended")),
        inventory_path=str(inventory) if inventory.is_file() else None,
        page_path=str(page) if page.is_file() else None,
        **extra,
    )


def _finish_close_out(
    state_root: Path,
    stack: dict[str, Any],
    message: str,
    *,
    now: datetime | str | None,
    **extra: Any,
) -> dict[str, Any]:
    arch = archive_stack(state_root, stack["stack_name"], now=now)
    inventory = Path(arch["archive_dir"]) / "stack" / "inventory.md"
    return _done_action(
        "archived",
        message=message,
        stack_name=stack["stack_name"],
        phase=stack["phase"],
        unattended=bool(stack.get("unattended")),
        inventory_path=str(inventory) if inventory.is_file() else None,
        archive=arch,
        **extra,
    )


def _route_close_out(
    state_root: Path,
    stack: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    step: str | None,
    report_path: str | Path | None,
    worker_reply: str | None,
    human_reply: str | None,
    now: datetime | str | None,
) -> dict[str, Any]:
    stack_name = stack["stack_name"]
    s_dir = stack_dir(state_root, stack_name)
    unattended = bool(stack.get("unattended"))
    phase = stack["phase"]
    reports_dir = s_dir / "reports"
    inv_path = s_dir / "inventory.md"
    page_path = s_dir / "close-out.md"

    if phase == "CLOSE_OUT":
        if worker_reply is None:
            # The run's own budget is usually spent by the time its pull requests merge.
            reset_budgets(state_root, stack_name, now=now)
            layer_dirs = [str(branch_dir(state_root, lyr["branch"])) for lyr in stack.get("layers", [])]
            return _emit_dispatch(
                state_root,
                step_id="inventory",
                worktree=worktree,
                report_path=reports_dir / "inventory.md",
                repo_root=repo_root,
                stack_name=stack_name,
                phase="CLOSE_OUT",
                unattended=unattended,
                inputs={"stack_json": str(s_dir / "stack.json"), "layer_dirs": layer_dirs},
                now=now,
            )

        active_step = step or ("resolve" if inv_path.is_file() else "inventory")
        eff_report = Path(report_path) if report_path else None
        parsed = parse_worker_reply(
            active_step,
            worker_reply,
            report_path=eff_report,
            purpose="close-out" if active_step == "resolve" else None,
        )
        if parsed.get("transient") or parsed.get("stopped"):
            stack["blocked"] = f"close_out_{active_step}_failed"
            save_stack(state_root, stack_name, stack, now=now)
            return _blocked_action(
                "close_out_step_failed",
                message=f"Close-out step {active_step} did not complete.",
                verbs=["retry", "abandon"],
                stack_name=stack_name,
                phase="CLOSE_OUT",
                unattended=unattended,
            )

        if active_step == "inventory":
            if eff_report and eff_report.is_file():
                shutil.copyfile(eff_report, inv_path)
            else:
                atomic_write_text(inv_path, worker_reply.rstrip("\n") + "\n")
            page_path.unlink(missing_ok=True)
            if parsed["open_items"] == 0:
                return _finish_close_out(
                    state_root, stack, f"No close-out follow-ups; archived stack {stack_name}.", now=now
                )
            return _emit_dispatch(
                state_root,
                step_id="resolve",
                worktree=worktree,
                report_path=reports_dir / "resolve-close-out.md",
                repo_root=repo_root,
                stack_name=stack_name,
                phase="CLOSE_OUT",
                unattended=unattended,
                inputs={"inventory": str(inv_path), "source": str(inv_path), "item_kind": "close-out"},
                options={"page_path": str(page_path)},
                purpose="close-out",
                now=now,
            )

        if active_step == "resolve":
            if eff_report and eff_report.is_file():
                shutil.copyfile(eff_report, s_dir / "resolve-close-out.md")
            if parsed.get("inventory_changes", 0) > 0:
                loop_res = increment_loop_counter(
                    state_root, counter="close_out_reinventory", stack_name=stack_name, cap=1, now=now
                )
                if loop_res["ok"]:
                    shutil.copyfile(inv_path, s_dir / "inventory-previous.md")
                    return _emit_dispatch(
                        state_root,
                        step_id="inventory",
                        worktree=worktree,
                        report_path=reports_dir / "inventory.md",
                        repo_root=repo_root,
                        stack_name=stack_name,
                        phase="CLOSE_OUT",
                        unattended=unattended,
                        inputs={
                            "stack_json": str(s_dir / "stack.json"),
                            "inventory_previous": str(s_dir / "inventory-previous.md"),
                            "resolve_close_out": str(s_dir / "resolve-close-out.md"),
                        },
                        now=now,
                    )
            stack = load_stack(state_root, stack_name)
            stack["phase"] = "WAITING_CLOSE_OUT_APPROVAL"
            save_stack(state_root, stack_name, stack, now=now)
            return _ask_close_out(state_root, stack)

    # WAITING_CLOSE_OUT_APPROVAL
    if worker_reply is not None:
        eff_report = Path(report_path) if report_path else None
        parsed = parse_worker_reply("tickets", worker_reply, report_path=eff_report)
        if parsed.get("transient") or parsed.get("stopped"):
            return _ask_close_out(
                state_root, stack, "Ticket writes did not complete; approve the items again or `skip` to archive."
            )
        return _finish_close_out(
            state_root,
            stack,
            f"Close-out complete; archived stack {stack_name}.",
            now=now,
            tickets=parsed.get("tickets", {}),
        )

    if not human_reply or not human_reply.strip():
        return _ask_close_out(state_root, stack)

    reply = human_reply.strip()
    low = reply.lower()
    if low in ("skip", "archive"):
        return _finish_close_out(
            state_root, stack, f"Skipped close-out items; archived stack {stack_name}.", now=now
        )

    items = _inventory_items(inv_path.read_text(encoding="utf-8")) if inv_path.is_file() else {}
    if low == "approve":
        if not items:
            return _ask_close_out(
                state_root, stack, f"No close-out items could be read from {inv_path}; nothing was written or archived."
            )
        accepted = [item for item, kind in items.items() if kind in ("draft", "repo-edit")]
        remaining = [item for item, kind in items.items() if kind not in ("draft", "repo-edit", "leave")]
        if remaining:
            return _ask_close_out(
                state_root,
                stack,
                f"Accepted: {', '.join(accepted) or 'none'}. Nothing was written. "
                f"Still waiting: {', '.join(remaining)}. Reply `approve {', '.join(remaining)}` "
                "(or only the ones you want), or `skip` to archive.",
                accepted_items=accepted,
                remaining_items=remaining,
            )
        return _finish_close_out(
            state_root,
            stack,
            f"Approved close-out; nothing was written. Archived stack {stack_name}.",
            now=now,
            accepted_items=accepted,
        )

    requested = [f"C{m}" for m in _APPROVE_ITEMS_RE.findall(reply)]
    if low.startswith("approve") and requested:
        unmatched = [item for item in requested if item not in items]
        if unmatched:
            return _ask_close_out(
                state_root,
                stack,
                f"Unknown close-out item(s): {', '.join(unmatched)}. Known items: {', '.join(items) or 'none'}.",
                unmatched_items=unmatched,
            )
        # Approval can come days after the inventory.
        reset_budgets(state_root, stack_name, now=now)
        return _emit_dispatch(
            state_root,
            step_id="tickets",
            worktree=worktree,
            report_path=reports_dir / "tickets.md",
            repo_root=repo_root,
            stack_name=stack_name,
            phase="WAITING_CLOSE_OUT_APPROVAL",
            unattended=unattended,
            inputs={"inventory": str(inv_path), "approved_items": requested},
            now=now,
        )

    return _ask_close_out(
        state_root, stack, "Nothing changed. Reply `approve`, `approve C1 ...`, `skip`, or `abandon`."
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def _handle_abandon(
    state_root: Path,
    *,
    stack_name: str | None,
    provisional_path: Path | None,
) -> dict[str, Any]:
    deleted: list[str] = []
    if provisional_path is not None:
        if _delete_tree(provisional_path):
            deleted.append(str(provisional_path))
        return _done_action(
            "abandoned",
            message="Abandoned provisional run (state directory removed; git refs untouched).",
            provisional_path=provisional_path,
            deleted=deleted,
        )
    assert stack_name is not None
    stack = load_stack(state_root, stack_name)
    for lyr in stack.get("layers", []):
        b_dir = branch_dir(state_root, lyr["branch"])
        if _delete_tree(b_dir):
            deleted.append(str(b_dir))
    s_dir = stack_dir(state_root, stack_name)
    if _delete_tree(s_dir):
        deleted.append(str(s_dir))
    return _done_action(
        "abandoned",
        message=f"Abandoned stack {stack_name} (state directories removed; git refs and PRs untouched).",
        stack_name=stack_name,
        deleted=deleted,
    )


def _find_layer_by_pr(stack: dict[str, Any], pr_num: int) -> int | None:
    for idx, lyr in enumerate(stack.get("layers", [])):
        if lyr.get("pr") == pr_num:
            return idx
    return None


def next_step(
    state_root: str | Path,
    *,
    worktree: str | Path,
    repo_root: str | Path,
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    branch: str | None = None,
    step: str | None = None,
    report_path: str | Path | None = None,
    worker_reply: str | None = None,
    human_reply: str | None = None,
    requirement: str | None = None,
    pr_states: dict[Any, Any] | None = None,
    release_result: dict[str, Any] | None = None,
    trunk: str | None = None,
    git_runner: GitRunner | None = None,
    gh_runner: GhRunner | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Run one atomic orchestrate transition step and return the next action payload."""
    root = Path(state_root).resolve()
    git = git_runner or _default_git_runner
    gh = gh_runner or default_gh_runner

    if requirement is not None:
        return _start_new_requirement(
            root,
            requirement=requirement,
            worktree=worktree,
            repo_root=repo_root,
            trunk=trunk,
            git=git,
            now=now,
        )

    loc = locate(
        root,
        message=human_reply if (stack_name is None and provisional_path is None) else None,
        stack_name=stack_name,
        provisional_path=provisional_path,
        current_branch=branch,
        worktree=worktree,
        git_runner=git,
        now=now,
    )

    if loc["status"] == "HALT":
        return _halt(
            loc.get("reason", "locate_halt"),
            message=loc.get("message", "Locate halted"),
            stack_name=loc.get("stack_name"),
            detail=loc,
        )
    if loc["status"] == "AMBIGUOUS":
        return _ask_human(
            "Boot",
            f"Ambiguous stack/branch match: {loc.get('reason')}. Specify --stack explicitly.",
            ["<stack-name>"],
            detail=loc,
        )

    # Global verb handling for provisional runs
    if loc["status"] == "PROVISIONAL":
        prov = validate_provisional_path(root, loc["provisional_path"])
        eff_human = human_reply
        if eff_human and eff_human.strip().lower() == "abandon":
            return _handle_abandon(root, stack_name=None, provisional_path=prov)
        if eff_human and eff_human.strip().lower() == "attend":
            downgrade_to_attended(root, provisional_path=prov, now=now)
            eff_human = None
        return _route_provisional(
            root,
            prov,
            worktree=worktree,
            repo_root=repo_root,
            step=step,
            report_path=report_path,
            worker_reply=worker_reply,
            human_reply=eff_human,
            git=git,
            gh=gh,
            now=now,
        )

    if loc["status"] == "NOT_FOUND":
        return _ask_human(
            "Boot",
            "No matching stack or provisional run found. Provide --requirement to start a new run or --stack to resume.",
            ["<requirement>"],
            detail=loc,
        )

    located_stack_name = loc["stack_name"]
    stack = loc["stack"]
    eff_human = human_reply

    if eff_human and eff_human.strip().lower() == "abandon":
        return _handle_abandon(root, stack_name=located_stack_name, provisional_path=None)

    if eff_human and eff_human.strip().lower() == "attend":
        downgrade_to_attended(root, stack_name=located_stack_name, now=now)
        stack = load_stack(root, located_stack_name)
        eff_human = None

    if eff_human:
        m_addr = _ADDRESS_RE.match(eff_human.strip())
        if m_addr:
            pr_num = int(m_addr.group(1))
            extra_text = (m_addr.group(2) or "").strip() or None
            idx = _find_layer_by_pr(stack, pr_num)
            if idx is None:
                return _halt(
                    "pr_not_in_stack",
                    message=f"PR #{pr_num} does not match any layer in stack {located_stack_name}.",
                    stack_name=located_stack_name,
                    phase=stack["phase"],
                    unattended=bool(stack.get("unattended")),
                )
            return _handle_reopen(
                root,
                stack,
                idx,
                reopen_text=extra_text,
                worktree=worktree,
                repo_root=repo_root,
                git=git,
                gh=gh,
                now=now,
            )

    # Stack-level blocked handling
    if stack.get("blocked"):
        if eff_human and eff_human.strip():
            reply = eff_human.strip()
            if stack["blocked"] == "budget_exceeded":
                reset_budgets(root, located_stack_name, now=now)
                stack = load_stack(root, located_stack_name)
            if reply.lower().startswith("fix "):
                append_line(stack_dir(root, located_stack_name) / "requirements.md", f"\n## Fix\n{reply[4:].strip()}")
            stack["blocked"] = None
            stack = save_stack(root, located_stack_name, stack, now=now)
            eff_human = None
        else:
            return _blocked_action(
                stack["blocked"],
                message=f"Stack {located_stack_name} is blocked ({stack['blocked']}).",
                verbs=["retry", "fix <direction>", "attend", "abandon"],
                stack_name=located_stack_name,
                phase=stack["phase"],
                unattended=bool(stack.get("unattended")),
            )

    live_pr_states: dict[str, dict[str, Any]] | None = None
    if pr_states is not None:
        rec = reconcile(
            root,
            located_stack_name,
            pr_states=pr_states,
            worktree=worktree,
            now=now,
        )
        if rec["status"] == "HALT":
            return _halt(
                rec.get("reason", "reconcile_halt"),
                message=f"Reconcile halted: {rec.get('reason')}",
                stack_name=located_stack_name,
                phase=stack["phase"],
                unattended=bool(stack.get("unattended")),
                detail=rec,
            )
        stack = rec["stack"]
        live_pr_states = rec.get("live_pr_states")

    phase = stack["phase"]
    if phase == "STACK_DECOMPOSITION":
        return _route_stack_decomposition(
            root,
            stack,
            worktree=worktree,
            repo_root=repo_root,
            report_path=report_path,
            worker_reply=worker_reply,
            human_reply=eff_human,
            git=git,
            gh=gh,
            now=now,
        )
    if phase == "WAITING_SPLIT_APPROVAL":
        return _route_waiting_split_approval(
            root,
            stack,
            worktree=worktree,
            repo_root=repo_root,
            human_reply=eff_human,
            git=git,
            gh=gh,
            now=now,
        )
    if phase in ("CLOSE_OUT", "WAITING_CLOSE_OUT_APPROVAL"):
        return _route_close_out(
            root,
            stack,
            worktree=worktree,
            repo_root=repo_root,
            step=step,
            report_path=report_path,
            worker_reply=worker_reply,
            human_reply=eff_human,
            now=now,
        )

    # phase == "LAYERS"
    return _route_layers(
        root,
        stack,
        worktree=worktree,
        repo_root=repo_root,
        branch=branch,
        step=step,
        report_path=report_path,
        worker_reply=worker_reply,
        human_reply=eff_human,
        release_result=release_result,
        live_pr_states=live_pr_states,
        git=git,
        gh=gh,
        now=now,
    )


def _route_layers(
    root: Path,
    stack: dict[str, Any],
    *,
    worktree: str | Path,
    repo_root: str | Path,
    branch: str | None,
    step: str | None,
    report_path: str | Path | None,
    worker_reply: str | None,
    human_reply: str | None,
    release_result: dict[str, Any] | None,
    live_pr_states: dict[str, dict[str, Any]] | None = None,
    git: GitRunner,
    gh: GhRunner,
    now: datetime | str | None,
) -> dict[str, Any]:
    located_stack_name = stack["stack_name"]
    if release_result is not None:
        return _handle_release_result(
            root,
            stack,
            release_result=release_result,
            worktree=worktree,
            repo_root=repo_root,
            git=git,
            gh=gh,
            now=now,
        )

    layers = stack.get("layers", [])
    if human_reply:
        m_reopen = _REOPEN_RE.match(human_reply.strip())
        if m_reopen:
            reopen_text = (m_reopen.group(1) or "").strip() or None
            target_idx: int | None = None
            if branch:
                target_idx = next((i for i, lyr in enumerate(layers) if lyr["branch"] == branch), None)
            if target_idx is None:
                target_idx = next((i for i, lyr in enumerate(layers) if lyr.get("status") == "RELEASED"), None)
            if target_idx is None:
                return _halt(
                    "no_released_layer_to_reopen",
                    message="No RELEASED layer available to reopen.",
                    stack_name=located_stack_name,
                    phase="LAYERS",
                    unattended=bool(stack.get("unattended")),
                )
            return _handle_reopen(
                root,
                stack,
                target_idx,
                reopen_text=reopen_text,
                worktree=worktree,
                repo_root=repo_root,
                git=git,
                gh=gh,
                now=now,
            )

    active_idx = stack.get("active_layer_index")
    if active_idx is None:
        next_pending = next((i for i, lyr in enumerate(layers) if lyr.get("status") == "PENDING"), None)
        if next_pending is not None:
            return _activate_layer(
                root,
                stack,
                next_pending,
                worktree=worktree,
                repo_root=repo_root,
                live_pr_states=live_pr_states,
                git=git,
                gh=gh,
                now=now,
            )
        return _done_action(
            "all_layers_released",
            message=f"All layers in stack {located_stack_name} are released.",
            stack_name=located_stack_name,
            phase="LAYERS",
            unattended=bool(stack.get("unattended")),
        )

    active_layer = layers[active_idx]
    active_branch = active_layer["branch"]
    b_dir = branch_dir(root, active_branch)
    if not (b_dir / "state.json").is_file():
        return _activate_layer(
            root,
            stack,
            active_idx,
            worktree=worktree,
            repo_root=repo_root,
            live_pr_states=live_pr_states,
            git=git,
            gh=gh,
            now=now,
        )

    state = load_state(root, active_branch)
    l_phase = state["lifecycle"]["phase"]

    if l_phase == "PLANNING":
        return _route_planning(
            root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            step=step,
            report_path=report_path,
            worker_reply=worker_reply,
            now=now,
        )
    if l_phase == "WAITING_PLAN_APPROVAL":
        return _route_waiting_plan_approval(
            root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            human_reply=human_reply,
            now=now,
        )
    if l_phase == "IMPLEMENTING":
        return _route_implementing(
            root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            step=step,
            report_path=report_path,
            worker_reply=worker_reply,
            git=git,
            now=now,
        )
    if l_phase == "AUDITING":
        return _route_auditing(
            root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            report_path=report_path,
            worker_reply=worker_reply,
            git=git,
            now=now,
        )
    if l_phase == "WAITING_RELEASE_APPROVAL":
        return _route_waiting_release_approval(
            root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            caller_branch=branch,
            step=step,
            report_path=report_path,
            worker_reply=worker_reply,
            human_reply=human_reply,
            live_pr_states=live_pr_states,
            git=git,
            now=now,
        )
    if l_phase == "BLOCKED":
        return _route_blocked(
            root,
            stack,
            state,
            worktree=worktree,
            repo_root=repo_root,
            step=step,
            report_path=report_path,
            worker_reply=worker_reply,
            human_reply=human_reply,
            now=now,
        )

    # RELEASED
    return _done_action(
        "layer_released",
        message=f"Layer {active_branch} is already RELEASED.",
        stack_name=located_stack_name,
        branch=active_branch,
        phase="RELEASED",
        unattended=bool(stack.get("unattended")),
    )
