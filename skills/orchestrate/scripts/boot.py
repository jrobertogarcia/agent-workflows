"""Boot operations: locate, reconcile, and read-only drift checks."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from paths import (
    ControlPlaneError,
    PathValidationError,
    branch_dir,
    get_git_common_dir,
    stacks_root,
    validate_provisional_path,
    validate_stack_name,
)
from state import (
    is_provisional_unattended,
    load_stack,
    load_state,
    save_stack,
    save_state,
)

PASS_TO_STEP: dict[str, str] = {
    "plan": "A1",
    "fix": "A1-fix",
    "short": "A1f",
    "verify": "A1-verify",
}

LEGACY_STEP_MAP: dict[str, str] = {
    "A2": "A1-verify",
    "A2f": "A1f",
}


def normalize_step_id(step_id: str | None) -> str | None:
    """Map retired legacy step IDs to their current equivalents."""
    if step_id is None:
        return None
    return LEGACY_STEP_MAP.get(step_id, step_id)


IN_PROGRESS_MARKERS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD")

GitRunner = Callable[[list[str], str | Path], subprocess.CompletedProcess[str]]
GhRunner = Callable[[int], dict[str, Any]]


def _default_git_runner(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _default_gh_pr_view(pr_number: int, *, worktree: str | Path | None = None) -> dict[str, Any]:
    if not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number <= 0:
        raise ValueError(f"Invalid PR number: {pr_number!r}")
    res = subprocess.run(
        ["gh", "pr", "view", str(pr_number), "--json", "state,url"],
        cwd=str(worktree) if worktree is not None else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        err = res.stderr.strip() or res.stdout.strip() or "gh pr view failed"
        raise ControlPlaneError(f"gh pr view {pr_number} failed: {err}")
    data = json.loads(res.stdout)
    if not isinstance(data, dict):
        raise ControlPlaneError(f"Unexpected gh pr view output for PR #{pr_number}")
    return data


def _scan_stacks(state_root: str | Path) -> dict[str, dict[str, Any]]:
    """Scan S/stacks/*/stack.json, ignoring archive and .start.* directories."""
    s_root = stacks_root(state_root)
    if not s_root.is_dir():
        return {}
    found: dict[str, dict[str, Any]] = {}
    for entry in sorted(s_root.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".start."):
            continue
        if not (entry / "stack.json").is_file():
            continue
        try:
            validate_stack_name(entry.name)
            found[entry.name] = load_stack(state_root, entry.name)
        except ControlPlaneError:
            continue
    return found


def _find_branch_match(
    stacks: dict[str, dict[str, Any]],
    current_branch: str | None,
) -> tuple[str, dict[str, Any]] | None:
    if not current_branch:
        return None
    for name, stack in stacks.items():
        for layer in stack.get("layers", []):
            if layer.get("branch") == current_branch:
                return name, layer
    return None


def _check_branch_conflict(
    named_stack: str,
    branch_match: tuple[str, dict[str, Any]] | None,
    current_branch: str | None,
) -> dict[str, Any] | None:
    if branch_match is None:
        return None
    b_stack, b_layer = branch_match
    if b_stack != named_stack and b_layer.get("status") != "RELEASED":
        return {
            "status": "AMBIGUOUS",
            "reason": "stack_branch_conflict",
            "named_stack": named_stack,
            "branch_stack": b_stack,
            "current_branch": current_branch,
        }
    return None


def locate(
    state_root: str | Path,
    *,
    message: str | None = None,
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    current_branch: str | None = None,
    git_common_dir: str | None = None,
    worktree: str | Path | None = None,
    git_runner: GitRunner | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Locate the target stack or provisional folder and verify git_common_dir."""
    runner = git_runner or _default_git_runner
    if current_branch is None and worktree is not None:
        br = runner(["branch", "--show-current"], worktree)
        if br.returncode == 0:
            current_branch = br.stdout.strip() or None
    if git_common_dir is None and worktree is not None:
        git_common_dir = get_git_common_dir(worktree=worktree)

    if provisional_path is not None:
        prov = validate_provisional_path(state_root, provisional_path)
        if not prov.is_dir():
            return {
                "status": "NOT_FOUND",
                "reason": "provisional_not_found",
                "provisional_path": str(prov),
            }
        return {
            "status": "PROVISIONAL",
            "provisional_path": str(prov),
            "unattended": is_provisional_unattended(prov),
            "remainder": (message or "").strip(),
        }

    stacks = _scan_stacks(state_root)
    branch_match = _find_branch_match(stacks, current_branch)

    located_name: str | None = None
    matched_by: str | None = None
    remainder = (message or "").strip()

    if stack_name is not None:
        validate_stack_name(stack_name)
        if stack_name not in stacks:
            return {
                "status": "NOT_FOUND",
                "reason": "stack_not_found",
                "stack_name": stack_name,
                "stacks": sorted(stacks.keys()),
            }
        conflict = _check_branch_conflict(stack_name, branch_match, current_branch)
        if conflict is not None:
            return conflict
        located_name = stack_name
        matched_by = "explicit_stack"
    elif remainder:
        parts = remainder.split(None, 1)
        first_token = parts[0]
        rest = parts[1].strip() if len(parts) > 1 else ""
        if first_token in stacks:
            conflict = _check_branch_conflict(first_token, branch_match, current_branch)
            if conflict is not None:
                return conflict
            located_name = first_token
            matched_by = "leading_token"
            remainder = rest
        elif ".start." in first_token:
            try:
                prov = validate_provisional_path(state_root, first_token)
            except PathValidationError:
                prov = None
            if prov is not None and prov.is_dir():
                return {
                    "status": "PROVISIONAL",
                    "provisional_path": str(prov),
                    "unattended": is_provisional_unattended(prov),
                    "remainder": rest,
                }

    if located_name is None and branch_match is not None:
        located_name = branch_match[0]
        matched_by = "current_branch"

    if located_name is None:
        return {
            "status": "NOT_FOUND",
            "reason": "no_matching_stack",
            "stacks": sorted(stacks.keys()),
            "current_branch": current_branch,
        }

    stack = stacks[located_name]
    backfilled = False
    if git_common_dir is not None:
        norm_actual = str(Path(git_common_dir).resolve())
        existing_common = stack.get("git_common_dir")
        if not existing_common:
            stack["git_common_dir"] = norm_actual
            stack = save_stack(state_root, located_name, stack, now=now)
            backfilled = True
        else:
            norm_expected = str(Path(existing_common).resolve())
            if norm_expected != norm_actual:
                return {
                    "status": "HALT",
                    "reason": "git_common_dir_mismatch",
                    "stack_name": located_name,
                    "expected_git_common_dir": existing_common,
                    "actual_git_common_dir": norm_actual,
                    "message": (
                        f"{located_name} belongs to the repository at {existing_common}; "
                        f"if this one moved from there, set git_common_dir in its stack.json "
                        f"to {norm_actual}."
                    ),
                }

    return {
        "status": "LOCATED",
        "stack_name": located_name,
        "matched_by": matched_by,
        "remainder": remainder,
        "backfilled_git_common_dir": backfilled,
        "stack": stack,
    }


def _normalize_pr_state(raw: Any, pr_number: int) -> dict[str, Any]:
    if isinstance(raw, str):
        return {"pr": pr_number, "state": raw.upper(), "url": None}
    if isinstance(raw, dict):
        state_val = str(raw.get("state", "")).upper()
        return {"pr": pr_number, "state": state_val, "url": raw.get("url")}
    raise ControlPlaneError(f"Invalid PR state representation for PR #{pr_number}: {raw!r}")


def reconcile(
    state_root: str | Path,
    stack_name: str,
    *,
    pr_states: dict[Any, Any] | None = None,
    gh_runner: GhRunner | None = None,
    worktree: str | Path | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Reconcile stack.json against layer state.json files and live PR states."""
    stack = load_stack(state_root, stack_name)
    layers = stack.get("layers", [])
    changed = False
    actions: list[str] = []

    active_idx = stack.get("active_layer_index")
    if isinstance(active_idx, int) and 0 <= active_idx < len(layers):
        active_layer = layers[active_idx]
        state_path = branch_dir(state_root, active_layer["branch"]) / "state.json"
        if state_path.is_file():
            layer_state = load_state(state_root, active_layer["branch"])
            if layer_state["lifecycle"]["phase"] == "RELEASED" and active_layer["status"] != "RELEASED":
                active_layer["status"] = "RELEASED"
                next_pending = next(
                    (i for i, lyr in enumerate(layers) if lyr.get("status") == "PENDING"),
                    None,
                )
                stack["active_layer_index"] = next_pending
                changed = True
                actions.append(f"marked {active_layer['branch']} RELEASED; active_layer_index={next_pending}")
            elif active_layer["status"] == "PENDING":
                active_layer["status"] = "ACTIVE"
                changed = True
                actions.append(f"marked {active_layer['branch']} ACTIVE")

    live_pr_states: dict[str, dict[str, Any]] = {}
    for layer in layers:
        if layer.get("status") == "RELEASED" and layer.get("pr") is not None:
            pr_num = int(layer["pr"])
            if pr_states is not None:
                raw = pr_states.get(pr_num, pr_states.get(str(pr_num)))
                if raw is None:
                    raise ControlPlaneError(f"Missing PR state for PR #{pr_num} in pr_states")
            elif gh_runner is not None:
                raw = gh_runner(pr_num)
            else:
                raw = _default_gh_pr_view(pr_num, worktree=worktree)
            live_pr_states[layer["branch"]] = _normalize_pr_state(raw, pr_num)

    for i, layer in enumerate(layers):
        branch = layer["branch"]
        pr_info = live_pr_states.get(branch)
        if layer.get("status") == "RELEASED" and pr_info and pr_info["state"] == "CLOSED":
            affected = []
            for upper in layers[i + 1 :]:
                upper_info = live_pr_states.get(upper["branch"])
                if not (
                    upper.get("status") == "RELEASED"
                    and upper_info
                    and upper_info["state"] in ("MERGED", "CLOSED")
                ):
                    affected.append(upper["branch"])
            if affected:
                if changed:
                    stack = save_stack(state_root, stack_name, stack, now=now)
                return {
                    "status": "HALT",
                    "reason": "closed_layer_with_active_above",
                    "closed_layer": branch,
                    "affected_layers": affected,
                    "live_pr_states": live_pr_states,
                    "actions": actions,
                    "stack": stack,
                }

    if (
        stack.get("phase") == "LAYERS"
        and len(layers) > 0
        and all(
            lyr.get("status") == "RELEASED"
            and live_pr_states.get(lyr["branch"], {}).get("state") in ("MERGED", "CLOSED")
            for lyr in layers
        )
    ):
        stack["phase"] = "CLOSE_OUT"
        stack["active_layer_index"] = None
        changed = True
        actions.append("transitioned stack phase to CLOSE_OUT")

    merged_target_needs_update = False
    merged_target_branch: str | None = None
    active_idx = stack.get("active_layer_index")
    if len(layers) > 1 and isinstance(active_idx, int) and 0 <= active_idx < len(layers):
        active_layer = layers[active_idx]
        target_branch: str | None = None
        state_path = branch_dir(state_root, active_layer["branch"]) / "state.json"
        if state_path.is_file():
            target_branch = load_state(state_root, active_layer["branch"])["git_anchor"]["target_branch"]
        elif active_idx > 0:
            target_branch = layers[active_idx - 1]["branch"]

        if target_branch and live_pr_states.get(target_branch, {}).get("state") == "MERGED":
            merged_target_needs_update = True
            merged_target_branch = target_branch

    if changed:
        stack = save_stack(state_root, stack_name, stack, now=now)

    return {
        "status": "OK",
        "changed": changed,
        "actions": actions,
        "live_pr_states": live_pr_states,
        "merged_target_needs_update": merged_target_needs_update,
        "merged_target_branch": merged_target_branch,
        "stack": stack,
    }


def _check_clean_worktree(runner: GitRunner, worktree: str | Path) -> dict[str, Any] | None:
    status_res = runner(["status", "--porcelain", "--untracked-files=all"], worktree)
    if status_res.returncode != 0:
        raise ControlPlaneError(f"git status failed: {status_res.stderr.strip()}")
    dirty_paths = [line for line in status_res.stdout.splitlines() if line.strip()]
    if dirty_paths:
        return {"status": "HALT", "check": 0, "reason": "dirty_worktree", "dirty_paths": dirty_paths}

    git_dir_res = runner(["rev-parse", "--git-dir"], worktree)
    if git_dir_res.returncode != 0:
        raise ControlPlaneError(f"git rev-parse --git-dir failed: {git_dir_res.stderr.strip()}")
    git_dir_path = Path(git_dir_res.stdout.strip())
    if not git_dir_path.is_absolute():
        git_dir_path = (Path(worktree) / git_dir_path).resolve()
    in_progress = [m for m in IN_PROGRESS_MARKERS if (git_dir_path / m).exists()]
    if in_progress:
        return {
            "status": "HALT",
            "check": 0,
            "reason": "in_progress_git_operation",
            "in_progress": in_progress,
        }
    return None


def _check_branch_anchor(
    runner: GitRunner, worktree: str | Path, expected_branch: str
) -> dict[str, Any] | None:
    branch_res = runner(["branch", "--show-current"], worktree)
    if branch_res.returncode != 0:
        raise ControlPlaneError(f"git branch --show-current failed: {branch_res.stderr.strip()}")
    actual_branch = branch_res.stdout.strip()
    if not actual_branch:
        return {
            "status": "HALT",
            "check": 1,
            "reason": "detached_head",
            "detached_head": True,
            "expected_branch": expected_branch,
            "actual_branch": None,
        }
    if actual_branch != expected_branch:
        return {
            "status": "HALT",
            "check": 1,
            "reason": "wrong_branch",
            "detached_head": False,
            "expected_branch": expected_branch,
            "actual_branch": actual_branch,
        }
    return None


def _check_base_sync(
    runner: GitRunner,
    worktree: str | Path,
    anchor: dict[str, Any],
    layers: list[dict[str, Any]],
    head_sha: str,
    tip_adopted: bool,
) -> dict[str, Any] | None:
    target = anchor["target_branch"]
    base_sha = anchor["base_sha"]
    sync_res = runner(["merge-base", "--is-ancestor", target, base_sha], worktree)
    if sync_res.returncode == 0:
        return None
    if sync_res.returncode != 1:
        err = sync_res.stderr.strip() or f"exit code {sync_res.returncode}"
        raise ControlPlaneError(f"git merge-base --is-ancestor {target} {base_sha} failed: {err}")

    layer_branches = {lyr["branch"] for lyr in layers}
    is_layer_target = target in layer_branches
    rewritten_res = runner(["merge-base", "--is-ancestor", base_sha, target], worktree)
    if rewritten_res.returncode not in (0, 1):
        err = rewritten_res.stderr.strip() or f"exit code {rewritten_res.returncode}"
        raise ControlPlaneError(f"git merge-base --is-ancestor {base_sha} {target} failed: {err}")
    upstream_rewritten = rewritten_res.returncode == 1
    unpushed_trunk: list[str] = []
    if not is_layer_target:
        origin_ref = f"origin/{target}"
        has_origin = runner(["rev-parse", "--verify", "--quiet", origin_ref], worktree)
        if has_origin.returncode == 0:
            rev_res = runner(["rev-list", "--oneline", f"{origin_ref}..{target}"], worktree)
            if rev_res.returncode == 0:
                unpushed_trunk = [line for line in rev_res.stdout.splitlines() if line.strip()]
    return {
        "status": "NEEDS_REBASE",
        "check": 4,
        "base_in_sync": False,
        "target_branch": target,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "tip_adopted": tip_adopted,
        "is_layer_target": is_layer_target,
        "upstream_rewritten": upstream_rewritten,
        "unpushed_trunk_commits": unpushed_trunk,
    }


def drift_check(
    state_root: str | Path,
    stack_name: str,
    *,
    worktree: str | Path,
    skip_base_check: bool = False,
    git_runner: GitRunner | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Run Boot drift checks 0-5 for the active layer (strictly read-only except 3a)."""
    runner = git_runner or _default_git_runner
    stack = load_stack(state_root, stack_name)
    layers = stack.get("layers", [])
    active_idx = stack.get("active_layer_index")
    if not isinstance(active_idx, int) or not (0 <= active_idx < len(layers)):
        return {"status": "OK", "skipped": True, "reason": "no_active_layer"}

    active_layer = layers[active_idx]
    if active_layer.get("status") != "ACTIVE":
        return {"status": "OK", "skipped": True, "reason": "active_layer_not_active"}

    state_path = branch_dir(state_root, active_layer["branch"]) / "state.json"
    if not state_path.is_file():
        return {"status": "OK", "skipped": True, "reason": "no_state_json"}

    state = load_state(state_root, active_layer["branch"])
    anchor = state["git_anchor"]
    phase = state["lifecycle"]["phase"]

    halt = _check_clean_worktree(runner, worktree)
    if halt is not None:
        return halt

    halt = _check_branch_anchor(runner, worktree, anchor["branch"])
    if halt is not None:
        return halt

    head_res = runner(["rev-parse", "HEAD"], worktree)
    if head_res.returncode != 0:
        raise ControlPlaneError(f"git rev-parse HEAD failed: {head_res.stderr.strip()}")
    head_sha = head_res.stdout.strip()
    old_tip = anchor["branch_tip_sha"]
    tip_adopted = False

    if head_sha != old_tip:
        exists_res = runner(["cat-file", "-e", f"{old_tip}^{{commit}}"], worktree)
        if exists_res.returncode != 0:
            return {
                "status": "HALT",
                "check": 3,
                "reason": "old_tip_missing",
                "old_tip_missing": True,
                "old_tip": old_tip,
                "new_tip": head_sha,
            }
        anc_res = runner(["merge-base", "--is-ancestor", old_tip, "HEAD"], worktree)
        if phase == "IMPLEMENTING" and anc_res.returncode == 0:
            state["git_anchor"]["branch_tip_sha"] = head_sha
            state = save_state(state_root, active_layer["branch"], state, now=now)
            tip_adopted = True
        else:
            log_res = runner(
                ["log", "--oneline", "--left-right", "--cherry-mark", f"{old_tip}...HEAD"],
                worktree,
            )
            commits = [line for line in log_res.stdout.splitlines() if line.strip()]
            return {
                "status": "HALT",
                "check": 3,
                "reason": "tip_moved",
                "old_tip_missing": False,
                "old_tip": old_tip,
                "new_tip": head_sha,
                "commits": commits,
            }

    if not skip_base_check:
        rebase_needed = _check_base_sync(runner, worktree, anchor, layers, head_sha, tip_adopted)
        if rebase_needed is not None:
            return rebase_needed

    resume_pass = state["lifecycle"]["pass"] if phase == "IMPLEMENTING" else None
    resume_step = PASS_TO_STEP[resume_pass] if resume_pass is not None else None

    return {
        "status": "OK",
        "check": 5,
        "base_in_sync": True,
        "skip_base_check": skip_base_check,
        "head_sha": head_sha,
        "tip_adopted": tip_adopted,
        "phase": phase,
        "resume_pass": resume_pass,
        "resume_step": resume_step,
    }
