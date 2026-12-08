"""Patch-id comparison and squash-merge-safe restack with ref snapshots and rollback."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from git_pr import (
    GitRunner,
    _current_branch,
    _proc_error,
    _rev_parse,
    default_git_runner,
    fresh_trunk,
    is_clean_worktree,
)
from paths import (
    ControlPlaneError,
    SHA40_RE,
    atomic_write_json,
    get_git_common_dir,
    stack_dir,
    utc_now,
    validate_branch_name,
)


def compute_patch_ids(
    worktree: str | Path,
    rev_range: str,
    *,
    git_runner: GitRunner | None = None,
) -> list[str]:
    """Return ordered stable patch-id hex digests for commits in rev_range."""
    git = git_runner or default_git_runner
    log_res = git(["log", "--reverse", "-p", "--format=%H", rev_range], worktree)
    if log_res.returncode != 0:
        raise ControlPlaneError(
            f"git log for patch-id failed ({rev_range}): {_proc_error(log_res, 'git log failed')}"
        )
    if not log_res.stdout.strip():
        return []

    patch_res = subprocess.run(
        ["git", "patch-id", "--stable"],
        cwd=str(worktree),
        input=log_res.stdout,
        capture_output=True,
        text=True,
        check=False,
    )
    if patch_res.returncode != 0:
        raise ControlPlaneError(
            f"git patch-id --stable failed: {_proc_error(patch_res, 'git patch-id failed')}"
        )

    ids: list[str] = []
    for line in patch_res.stdout.splitlines():
        parts = line.strip().split()
        if parts:
            ids.append(parts[0])
    return ids


def compare_patch_ids(
    worktree: str | Path,
    range_a: str,
    range_b: str,
    *,
    git_runner: GitRunner | None = None,
) -> dict[str, Any]:
    """Compare ordered stable patch-id lists for two revision ranges."""
    local_ids = compute_patch_ids(worktree, range_a, git_runner=git_runner)
    remote_ids = compute_patch_ids(worktree, range_b, git_runner=git_runner)
    match = local_ids == remote_ids
    return {
        "status": "OK" if match else "MISMATCH",
        "match": match,
        "range_a": range_a,
        "range_b": range_b,
        "local_patch_ids": local_ids,
        "remote_patch_ids": remote_ids,
    }


def resolve_snapshot_path(
    worktree: str | Path,
    snapshot_path: str | Path | None = None,
    *,
    state_root: str | Path | None = None,
    stack_name: str | None = None,
) -> Path:
    """Resolve snapshot file location: explicit, S/stacks/<stack>/, or git common dir."""
    if snapshot_path is not None:
        return Path(snapshot_path)
    if state_root is not None and stack_name is not None:
        return stack_dir(state_root, stack_name) / "restack-snapshot.json"
    return Path(get_git_common_dir(worktree=worktree)) / "orchestrate-restack-snapshot.json"


def snapshot_refs(
    worktree: str | Path,
    branches: list[str],
    snapshot_path: str | Path,
    *,
    git_runner: GitRunner | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Atomically snapshot orig_branch, orig_head, and every local branch ref SHA."""
    git = git_runner or default_git_runner
    deduped: list[str] = []
    seen: set[str] = set()
    for branch in branches:
        validate_branch_name(branch)
        if branch not in seen:
            seen.add(branch)
            deduped.append(branch)

    orig_branch = _current_branch(worktree, git)
    orig_head = _rev_parse(worktree, "HEAD", git)
    if not orig_head:
        raise ControlPlaneError("Could not resolve HEAD while creating ref snapshot")

    refs: dict[str, str] = {}
    for branch in deduped:
        sha = _rev_parse(worktree, f"refs/heads/{branch}", git)
        if not sha:
            raise ControlPlaneError(f"Cannot snapshot missing local branch: {branch}")
        refs[branch] = sha

    payload: dict[str, Any] = {
        "version": 1,
        "created_at": utc_now(now),
        "worktree": str(Path(worktree).resolve()),
        "orig_branch": orig_branch,
        "orig_head": orig_head,
        "refs": refs,
    }
    target = Path(snapshot_path)
    atomic_write_json(target, payload)
    return {
        "status": "OK",
        "snapshot_path": str(target),
        "snapshot": payload,
    }


def _has_in_progress_rebase(worktree: str | Path, git: GitRunner) -> bool:
    res = git(["rev-parse", "--path-format=absolute", "--git-dir"], worktree)
    if res.returncode != 0 or not res.stdout.strip():
        return False
    git_dir = Path(res.stdout.strip())
    return (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()


def rollback_refs(
    worktree: str | Path,
    snapshot_path: str | Path,
    *,
    git_runner: GitRunner | None = None,
) -> dict[str, Any]:
    """Abort any in-progress rebase and restore all snapshotted branch refs and HEAD."""
    git = git_runner or default_git_runner
    target = Path(snapshot_path)
    if not target.is_file():
        raise FileNotFoundError(f"Snapshot file not found: {target}")
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("refs"), dict):
        raise ControlPlaneError(f"Invalid snapshot file format: {target}")

    refs: dict[str, str] = data["refs"]
    orig_branch: str | None = data.get("orig_branch")
    orig_head: str | None = data.get("orig_head")

    for branch, sha in refs.items():
        validate_branch_name(branch)
        if not isinstance(sha, str) or not SHA40_RE.match(sha):
            raise ControlPlaneError(f"Invalid SHA {sha!r} for branch {branch!r} in snapshot")
    if orig_branch is not None:
        validate_branch_name(orig_branch)
    if orig_head is not None and (not isinstance(orig_head, str) or not SHA40_RE.match(orig_head)):
        raise ControlPlaneError(f"Invalid orig_head {orig_head!r} in snapshot")

    if _has_in_progress_rebase(worktree, git):
        abort_res = git(["rebase", "--abort"], worktree)
        if abort_res.returncode != 0:
            raise ControlPlaneError(
                f"git rebase --abort failed during rollback: {_proc_error(abort_res, 'rebase --abort failed')}"
            )

    # Detach HEAD before rewriting refs so updating the checked-out branch never desyncs the index.
    if orig_head:
        detach_res = git(["checkout", "--detach", "--force", orig_head], worktree)
        if detach_res.returncode != 0:
            raise ControlPlaneError(
                f"git checkout --detach failed during rollback: {_proc_error(detach_res, 'checkout --detach failed')}"
            )

    for branch, sha in refs.items():
        upd_res = git(["update-ref", f"refs/heads/{branch}", sha], worktree)
        if upd_res.returncode != 0:
            raise ControlPlaneError(
                f"git update-ref failed for {branch}: {_proc_error(upd_res, 'update-ref failed')}"
            )

    if orig_branch:
        co_res = git(["checkout", "-f", orig_branch], worktree)
        if co_res.returncode != 0:
            raise ControlPlaneError(
                f"git checkout -f {orig_branch} failed during rollback: {_proc_error(co_res, 'checkout failed')}"
            )
        if orig_head:
            reset_res = git(["reset", "--hard", orig_head], worktree)
            if reset_res.returncode != 0:
                raise ControlPlaneError(
                    f"git reset --hard failed during rollback: {_proc_error(reset_res, 'reset --hard failed')}"
                )
    elif orig_head:
        co_res = git(["checkout", "--detach", "--force", orig_head], worktree)
        if co_res.returncode != 0:
            raise ControlPlaneError(
                f"git checkout --detach failed during rollback: {_proc_error(co_res, 'checkout --detach failed')}"
            )

    for branch, expected_sha in refs.items():
        actual_sha = _rev_parse(worktree, f"refs/heads/{branch}", git)
        if actual_sha != expected_sha:
            raise ControlPlaneError(
                f"Rollback verification failed for {branch}: expected {expected_sha}, got {actual_sha}"
            )

    return {
        "status": "ROLLED_BACK",
        "snapshot_path": str(target),
        "orig_branch": orig_branch,
        "orig_head": orig_head,
        "restored": refs,
    }


def _verify_restack_patch_ids(
    worktree: str | Path,
    layers: list[str],
    *,
    base_layer: str | None,
    squash_merged_onto_trunk: bool,
    resolved_snapshot: Path,
    git: GitRunner,
) -> dict[str, Any] | None:
    for idx, layer in enumerate(layers):
        if idx == 0:
            parent_for_layer = None if squash_merged_onto_trunk else base_layer
        else:
            parent_for_layer = layers[idx - 1]
        if parent_for_layer is None:
            continue
        if not _rev_parse(worktree, f"origin/{parent_for_layer}", git):
            continue
        if not _rev_parse(worktree, f"origin/{layer}", git):
            continue
        cmp = compare_patch_ids(
            worktree,
            f"{parent_for_layer}..{layer}",
            f"origin/{parent_for_layer}..origin/{layer}",
            git_runner=git,
        )
        if not cmp["match"]:
            rollback_refs(worktree, resolved_snapshot, git_runner=git)
            return {
                "status": "HALT",
                "reason": "patch_id_mismatch",
                "layer": layer,
                "parent": parent_for_layer,
                "local_patch_ids": cmp["local_patch_ids"],
                "remote_patch_ids": cmp["remote_patch_ids"],
                "rolled_back": True,
                "snapshot_path": str(resolved_snapshot),
            }
    return None


def _verify_restack_cherry_pick(
    worktree: str | Path,
    layers: list[str],
    trunk: str,
    *,
    squash_merged_onto_trunk: bool,
    old_base_sha: str | None,
    resolved_snapshot: Path,
    git: GitRunner,
) -> dict[str, Any] | None:
    fetch_res = git(["fetch", "origin"], worktree)
    if fetch_res.returncode != 0:
        rollback_refs(worktree, resolved_snapshot, git_runner=git)
        return {
            "status": "HALT",
            "reason": "fetch_failed",
            "rolled_back": True,
            "snapshot_path": str(resolved_snapshot),
            "error": _proc_error(fetch_res, "git fetch origin failed"),
        }
    for layer in layers:
        if not _rev_parse(worktree, f"origin/{layer}", git):
            continue
        cp_cmd = [
            "log",
            "--oneline",
            "--cherry-pick",
            "--right-only",
            f"{layer}...origin/{layer}",
            "--not",
            f"origin/{trunk}",
        ]
        if squash_merged_onto_trunk and old_base_sha:
            cp_cmd.append(old_base_sha)
        cp_res = git(cp_cmd, worktree)
        if cp_res.returncode != 0:
            rollback_refs(worktree, resolved_snapshot, git_runner=git)
            return {
                "status": "HALT",
                "reason": "cherry_pick_check_failed",
                "layer": layer,
                "rolled_back": True,
                "snapshot_path": str(resolved_snapshot),
                "error": _proc_error(cp_res, "cherry-pick check failed"),
            }
        commits = [line.strip() for line in cp_res.stdout.splitlines() if line.strip()]
        if commits:
            rollback_refs(worktree, resolved_snapshot, git_runner=git)
            return {
                "status": "HALT",
                "reason": "unintegrated_remote_commits",
                "layer": layer,
                "commits": commits,
                "rolled_back": True,
                "snapshot_path": str(resolved_snapshot),
            }
    return None


def restack_layers(
    worktree: str | Path,
    layers: list[str],
    trunk: str,
    *,
    base_layer: str | None = None,
    old_base_sha: str | None = None,
    approved_sha: str | None = None,
    squash_merged_onto_trunk: bool = False,
    snapshot_path: str | Path | None = None,
    state_root: str | Path | None = None,
    stack_name: str | None = None,
    skip_patch_id_check: bool = False,
    skip_fetch: bool = False,
    git_runner: GitRunner | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Bottom-up git rebase --onto restack with pre-rebase ref snapshots and automatic rollback."""
    validate_branch_name(trunk)
    if not layers:
        raise ValueError("layers must be a non-empty list of branches to restack")
    for layer in layers:
        validate_branch_name(layer)
    if base_layer is not None:
        validate_branch_name(base_layer)
    if old_base_sha is not None and not SHA40_RE.match(old_base_sha):
        raise ValueError(f"old_base_sha must be a 40-hex SHA, got {old_base_sha!r}")
    if approved_sha is not None and not SHA40_RE.match(approved_sha):
        raise ValueError(f"approved_sha must be a 40-hex SHA, got {approved_sha!r}")

    git = git_runner or default_git_runner

    if not is_clean_worktree(worktree, git_runner=git):
        return {
            "status": "HALT",
            "reason": "dirty_worktree",
            "error": "Worktree has uncommitted or untracked changes",
        }

    local_trunk_behind = False
    trunk_worktree: str | None = None
    if squash_merged_onto_trunk:
        if not old_base_sha:
            return {
                "status": "HALT",
                "reason": "missing_old_base_sha",
                "error": "old_base_sha is required when squash_merged_onto_trunk is set",
            }
        ft = fresh_trunk(worktree, trunk, git_runner=git)
        if ft["status"] != "OK":
            return ft
        local_trunk_behind = bool(ft["local_trunk_behind"])
        trunk_worktree = ft["trunk_worktree"]
        first_new_parent = f"origin/{trunk}"
        first_old_parent_sha = old_base_sha
    else:
        if not base_layer:
            return {
                "status": "HALT",
                "reason": "missing_base_layer",
                "error": "base_layer is required when squash_merged_onto_trunk is false",
            }
        first_new_parent = base_layer
        first_old_parent_sha = old_base_sha or _rev_parse(worktree, f"origin/{base_layer}", git)
        if not first_old_parent_sha:
            return {
                "status": "HALT",
                "reason": "missing_old_base_sha",
                "error": f"Could not determine old base SHA (supply old_base_sha or ensure origin/{base_layer} exists)",
            }

    participating = ([base_layer] if base_layer else []) + list(layers)
    resolved_snapshot = resolve_snapshot_path(
        worktree,
        snapshot_path,
        state_root=state_root,
        stack_name=stack_name,
    )
    snap_info = snapshot_refs(worktree, participating, resolved_snapshot, git_runner=git, now=now)
    snap_refs: dict[str, str] = snap_info["snapshot"]["refs"]
    orig_branch: str | None = snap_info["snapshot"]["orig_branch"]

    for idx, layer in enumerate(layers):
        if idx == 0:
            new_parent = first_new_parent
            old_parent_sha = first_old_parent_sha
        else:
            prev_layer = layers[idx - 1]
            new_parent = prev_layer
            old_parent_sha = snap_refs[prev_layer]

        rb_res = git(["rebase", "--onto", new_parent, old_parent_sha, layer], worktree)
        if rb_res.returncode != 0:
            diff_res = git(["diff", "--name-only", "--diff-filter=U"], worktree)
            conflicted = [line.strip() for line in diff_res.stdout.splitlines() if line.strip()]
            rollback_refs(worktree, resolved_snapshot, git_runner=git)
            return {
                "status": "HALT",
                "reason": "rebase_conflict",
                "layer": layer,
                "conflicted_files": conflicted,
                "rolled_back": True,
                "snapshot_path": str(resolved_snapshot),
                "error": _proc_error(rb_res, f"git rebase --onto failed on {layer}"),
            }

    if orig_branch:
        co_res = git(["checkout", orig_branch], worktree)
        if co_res.returncode != 0:
            rollback_refs(worktree, resolved_snapshot, git_runner=git)
            return {
                "status": "HALT",
                "reason": "restore_branch_failed",
                "branch": orig_branch,
                "rolled_back": True,
                "snapshot_path": str(resolved_snapshot),
                "error": _proc_error(co_res, f"git checkout {orig_branch} failed"),
            }

    if approved_sha and base_layer:
        actual_base = _rev_parse(worktree, f"refs/heads/{base_layer}", git)
        if actual_base != approved_sha:
            rollback_refs(worktree, resolved_snapshot, git_runner=git)
            return {
                "status": "HALT",
                "reason": "base_layer_moved",
                "layer": base_layer,
                "expected_sha": approved_sha,
                "actual_sha": actual_base,
                "rolled_back": True,
                "snapshot_path": str(resolved_snapshot),
            }

    if not skip_patch_id_check:
        halt = _verify_restack_patch_ids(
            worktree,
            layers,
            base_layer=base_layer,
            squash_merged_onto_trunk=squash_merged_onto_trunk,
            resolved_snapshot=resolved_snapshot,
            git=git,
        )
        if halt is not None:
            return halt

    if not skip_fetch:
        halt = _verify_restack_cherry_pick(
            worktree,
            layers,
            trunk,
            squash_merged_onto_trunk=squash_merged_onto_trunk,
            old_base_sha=old_base_sha,
            resolved_snapshot=resolved_snapshot,
            git=git,
        )
        if halt is not None:
            return halt

    leases: dict[str, str] = {}
    new_tips: dict[str, str | None] = {}
    for branch in participating:
        new_tips[branch] = _rev_parse(worktree, f"refs/heads/{branch}", git)
        origin_sha = _rev_parse(worktree, f"origin/{branch}", git)
        if origin_sha:
            leases[branch] = origin_sha

    return {
        "status": "OK",
        "base_layer": base_layer,
        "layers": list(layers),
        "squash_merged_onto_trunk": squash_merged_onto_trunk,
        "local_trunk_behind": local_trunk_behind,
        "trunk_worktree": trunk_worktree,
        "snapshot_path": str(resolved_snapshot),
        "new_tips": new_tips,
        "leases": leases,
    }
