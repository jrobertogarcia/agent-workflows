"""Deterministic git branch, fresh-trunk, and PR release plumbing."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from draft import parse_pr_draft
from paths import ControlPlaneError, SHA40_RE, validate_branch_name
from state import load_stack

GitRunner = Callable[[list[str], str | Path], subprocess.CompletedProcess[str]]
GhRunner = Callable[[list[str], str | Path], subprocess.CompletedProcess[str]]


def default_git_runner(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def default_gh_runner(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _proc_error(res: subprocess.CompletedProcess[str], fallback: str) -> str:
    return res.stderr.strip() or res.stdout.strip() or fallback


def _rev_parse(worktree: str | Path, rev: str, git: GitRunner) -> str | None:
    res = git(["rev-parse", "--verify", "--quiet", rev], worktree)
    if res.returncode != 0:
        return None
    sha = res.stdout.strip()
    return sha or None


def _current_branch(worktree: str | Path, git: GitRunner) -> str | None:
    res = git(["symbolic-ref", "--quiet", "--short", "HEAD"], worktree)
    if res.returncode != 0:
        return None
    name = res.stdout.strip()
    return name or None


def is_clean_worktree(
    worktree: str | Path,
    *,
    git_runner: GitRunner | None = None,
) -> bool:
    """Return True if worktree has no modified, staged, or untracked files."""
    git = git_runner or default_git_runner
    res = git(["status", "--porcelain", "--untracked-files=all"], worktree)
    if res.returncode != 0:
        raise ControlPlaneError(f"git status failed: {_proc_error(res, 'git status failed')}")
    return res.stdout.strip() == ""


def find_branch_worktree(
    worktree: str | Path,
    branch: str,
    *,
    git_runner: GitRunner | None = None,
) -> str | None:
    """Return the worktree path that has refs/heads/<branch> checked out, or None."""
    validate_branch_name(branch)
    git = git_runner or default_git_runner
    res = git(["worktree", "list", "--porcelain"], worktree)
    if res.returncode != 0:
        raise ControlPlaneError(
            f"git worktree list failed: {_proc_error(res, 'git worktree list failed')}"
        )
    target_ref = f"refs/heads/{branch}"
    current_path: str | None = None
    for line in res.stdout.splitlines():
        if not line.strip():
            current_path = None
            continue
        if line.startswith("worktree "):
            current_path = line[len("worktree ") :].strip()
        elif line.startswith("branch ") and current_path is not None:
            if line[len("branch ") :].strip() == target_ref:
                return current_path
    return None


def fresh_trunk(
    worktree: str | Path,
    trunk: str,
    *,
    git_runner: GitRunner | None = None,
) -> dict[str, Any]:
    """Fetch origin/<trunk>, fast-forward local <trunk> when safe, tolerate worktree behind."""
    validate_branch_name(trunk)
    git = git_runner or default_git_runner

    fetch_res = git(["fetch", "origin", trunk], worktree)
    if fetch_res.returncode != 0:
        return {
            "status": "HALT",
            "reason": "fetch_trunk_failed",
            "trunk": trunk,
            "error": _proc_error(fetch_res, f"git fetch origin {trunk} failed"),
        }

    origin_sha = _rev_parse(worktree, f"origin/{trunk}", git)
    if not origin_sha:
        return {
            "status": "HALT",
            "reason": "origin_trunk_missing",
            "trunk": trunk,
            "error": f"Could not resolve origin/{trunk}",
        }

    trunk_wt = find_branch_worktree(worktree, trunk, git_runner=git)
    if trunk_wt is None:
        ff_res = git(["fetch", ".", f"origin/{trunk}:{trunk}"], worktree)
        if ff_res.returncode == 0:
            return {
                "status": "OK",
                "trunk": trunk,
                "trunk_ref": f"origin/{trunk}",
                "origin_trunk_sha": origin_sha,
                "local_trunk_updated": True,
                "local_trunk_behind": False,
                "trunk_worktree": None,
            }
        local_sha = _rev_parse(worktree, f"refs/heads/{trunk}", git)
        return {
            "status": "OK",
            "trunk": trunk,
            "trunk_ref": f"origin/{trunk}",
            "origin_trunk_sha": origin_sha,
            "local_trunk_updated": False,
            "local_trunk_behind": local_sha != origin_sha,
            "trunk_worktree": None,
        }

    local_sha = _rev_parse(worktree, f"refs/heads/{trunk}", git)
    return {
        "status": "OK",
        "trunk": trunk,
        "trunk_ref": f"origin/{trunk}",
        "origin_trunk_sha": origin_sha,
        "local_trunk_updated": False,
        "local_trunk_behind": local_sha != origin_sha,
        "trunk_worktree": trunk_wt,
    }


def _branches_in_order(listed: list[str], expected: list[str]) -> bool:
    it = iter(listed)
    return all(branch in it for branch in expected)


def _check_gh_stack_view(
    worktree: str | Path,
    expected: list[str],
    gh: GhRunner,
) -> bool:
    res = gh(["stack", "view", "--json"], worktree)
    if res.returncode != 0:
        return False
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return False
    branches = data.get("branches") if isinstance(data, dict) else None
    if not isinstance(branches, list):
        return False
    names = [entry.get("name") for entry in branches if isinstance(entry, dict) and isinstance(entry.get("name"), str)]
    return _branches_in_order(names, expected)


def _ensure_gh_stack_tracking(
    worktree: str | Path,
    trunk: str,
    expected: list[str],
    gh: GhRunner,
) -> dict[str, Any] | None:
    if _check_gh_stack_view(worktree, expected, gh):
        return None
    init_res = gh(["stack", "init", "--base", trunk, *expected], worktree)
    if init_res.returncode != 0:
        return {
            "status": "HALT",
            "reason": "gh_stack_init_failed",
            "error": _proc_error(init_res, "gh stack init failed"),
        }
    if not _check_gh_stack_view(worktree, expected, gh):
        return {
            "status": "HALT",
            "reason": "gh_stack_tracking_failed",
            "expected_branches": expected,
            "error": "gh stack view --json still does not list expected branches in order",
        }
    return None


def _create_branch_from_trunk(
    worktree: str | Path,
    branch: str,
    trunk: str,
    *,
    branch_exists: bool,
    cur: str | None,
    stacked: bool,
    git: GitRunner,
    gh: GhRunner,
) -> dict[str, Any]:
    ft = fresh_trunk(worktree, trunk, git_runner=git)
    if ft["status"] != "OK":
        return ft
    origin_trunk_sha = ft["origin_trunk_sha"]

    if not branch_exists:
        sw = git(["switch", "-c", branch, origin_trunk_sha], worktree)
        if sw.returncode != 0:
            return {
                "status": "HALT",
                "reason": "branch_create_failed",
                "branch": branch,
                "error": _proc_error(sw, f"git switch -c {branch} failed"),
            }
        new_cur = _current_branch(worktree, git)
        head = _rev_parse(worktree, "HEAD", git)
        if new_cur != branch or head != origin_trunk_sha:
            return {
                "status": "HALT",
                "reason": "branch_creation_mismatch",
                "expected_branch": branch,
                "actual_branch": new_cur,
                "expected_sha": origin_trunk_sha,
                "actual_sha": head,
            }
    else:
        if cur != branch:
            return {
                "status": "HALT",
                "reason": "wrong_branch",
                "expected_branch": branch,
                "actual_branch": cur,
            }
        ahead = git(["rev-list", f"origin/{trunk}..HEAD"], worktree)
        if ahead.returncode != 0:
            return {
                "status": "HALT",
                "reason": "rev_list_failed",
                "error": _proc_error(ahead, "git rev-list failed"),
            }
        if ahead.stdout.strip():
            return {
                "status": "HALT",
                "reason": "branch_ahead_of_trunk",
                "branch": branch,
                "commits": [line.strip() for line in ahead.stdout.splitlines() if line.strip()],
            }

    if stacked:
        halt = _ensure_gh_stack_tracking(worktree, trunk, [branch], gh)
        if halt is not None:
            return halt

    head = _rev_parse(worktree, "HEAD", git)
    return {
        "status": "OK",
        "branch": branch,
        "target_branch": trunk,
        "base_sha": head,
        "branch_tip_sha": head,
        "local_trunk_behind": ft["local_trunk_behind"],
        "trunk_worktree": ft["trunk_worktree"],
    }


def _create_branch_on_parent(
    worktree: str | Path,
    branch: str,
    trunk: str,
    parent: str,
    *,
    branch_exists: bool,
    cur: str | None,
    open_layers: list[str] | None,
    has_merged_lower: bool,
    git: GitRunner,
    gh: GhRunner,
) -> dict[str, Any]:
    if cur != parent and not (branch_exists and cur == branch):
        return {
            "status": "HALT",
            "reason": "wrong_branch",
            "expected_branch": parent if not branch_exists else branch,
            "actual_branch": cur,
        }

    layers_to_check = list(open_layers) if open_layers else []
    for layer in layers_to_check:
        validate_branch_name(layer)

    if layers_to_check:
        if has_merged_lower:
            fetch_res = git(["fetch", "origin"], worktree)
            if fetch_res.returncode != 0:
                return {
                    "status": "HALT",
                    "reason": "fetch_failed",
                    "error": _proc_error(fetch_res, "git fetch origin failed"),
                }
            for layer in layers_to_check:
                cp = git(
                    [
                        "log",
                        "--oneline",
                        "--cherry-pick",
                        "--right-only",
                        f"{layer}...origin/{layer}",
                        "--not",
                        f"origin/{trunk}",
                    ],
                    worktree,
                )
                if cp.returncode != 0:
                    return {
                        "status": "HALT",
                        "reason": "cherry_pick_check_failed",
                        "layer": layer,
                        "error": _proc_error(cp, "cherry-pick check failed"),
                    }
                commits = [line.strip() for line in cp.stdout.splitlines() if line.strip()]
                if commits:
                    return {
                        "status": "HALT",
                        "reason": "unintegrated_remote_commits",
                        "layer": layer,
                        "commits": commits,
                    }

        for layer in layers_to_check:
            local_sha = _rev_parse(worktree, f"refs/heads/{layer}", git)
            remote_sha = _rev_parse(worktree, f"origin/{layer}", git)
            if not local_sha or not remote_sha or local_sha != remote_sha:
                return {
                    "status": "HALT",
                    "reason": "open_layer_out_of_sync",
                    "layer": layer,
                    "local_sha": local_sha,
                    "remote_sha": remote_sha,
                }

    parent_sha = _rev_parse(worktree, f"refs/heads/{parent}", git)
    if not parent_sha:
        return {
            "status": "HALT",
            "reason": "parent_branch_missing",
            "parent": parent,
        }

    if not branch_exists:
        expected_tracking = layers_to_check if layers_to_check else [parent]
        halt = _ensure_gh_stack_tracking(worktree, trunk, expected_tracking, gh)
        if halt is not None:
            return halt

        add_res = gh(["stack", "add", branch], worktree)
        if add_res.returncode != 0:
            return {
                "status": "HALT",
                "reason": "gh_stack_add_failed",
                "branch": branch,
                "error": _proc_error(add_res, f"gh stack add {branch} failed"),
            }
        new_cur = _current_branch(worktree, git)
        head = _rev_parse(worktree, "HEAD", git)
        if new_cur != branch or head != parent_sha:
            return {
                "status": "HALT",
                "reason": "branch_creation_mismatch",
                "expected_branch": branch,
                "actual_branch": new_cur,
                "expected_sha": parent_sha,
                "actual_sha": head,
            }
    else:
        if cur != branch:
            return {
                "status": "HALT",
                "reason": "wrong_branch",
                "expected_branch": branch,
                "actual_branch": cur,
            }
        ahead = git(["rev-list", f"{parent}..HEAD"], worktree)
        if ahead.returncode != 0:
            return {
                "status": "HALT",
                "reason": "rev_list_failed",
                "error": _proc_error(ahead, "git rev-list failed"),
            }
        if ahead.stdout.strip():
            return {
                "status": "HALT",
                "reason": "branch_ahead_of_parent",
                "branch": branch,
                "parent": parent,
                "commits": [line.strip() for line in ahead.stdout.splitlines() if line.strip()],
            }

    head = _rev_parse(worktree, "HEAD", git)
    return {
        "status": "OK",
        "branch": branch,
        "target_branch": parent,
        "base_sha": head,
        "branch_tip_sha": head,
        "local_trunk_behind": False,
        "trunk_worktree": None,
    }


def create_branch(
    worktree: str | Path,
    branch: str,
    trunk: str,
    *,
    parent: str | None = None,
    stacked: bool = False,
    open_layers: list[str] | None = None,
    has_merged_lower: bool = False,
    git_runner: GitRunner | None = None,
    gh_runner: GhRunner | None = None,
) -> dict[str, Any]:
    """Create or verify a feature branch off origin/<trunk> or on a stacked parent."""
    validate_branch_name(branch)
    validate_branch_name(trunk)
    if parent is not None:
        validate_branch_name(parent)
    git = git_runner or default_git_runner
    gh = gh_runner or default_gh_runner

    if not is_clean_worktree(worktree, git_runner=git):
        return {
            "status": "HALT",
            "reason": "dirty_worktree",
            "error": "Worktree has uncommitted or untracked changes",
        }

    branch_exists = _rev_parse(worktree, f"refs/heads/{branch}", git) is not None
    cur = _current_branch(worktree, git)

    if parent is None:
        return _create_branch_from_trunk(
            worktree,
            branch,
            trunk,
            branch_exists=branch_exists,
            cur=cur,
            stacked=stacked,
            git=git,
            gh=gh,
        )
    return _create_branch_on_parent(
        worktree,
        branch,
        trunk,
        parent,
        branch_exists=branch_exists,
        cur=cur,
        open_layers=open_layers,
        has_merged_lower=has_merged_lower,
        git=git,
        gh=gh,
    )


def normalize_pr_text(text: str) -> str:
    """Normalize CRLF/LF line endings and strip trailing whitespace on each line."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in normalized.split("\n")).rstrip("\n")


def _extract_stack_pr_sets(payload: Any) -> list[set[int]]:
    """Extract pull_requests[].number sets from gh api repos/{owner}/{repo}/stacks output."""
    stacks_list: list[Any]
    if isinstance(payload, list):
        stacks_list = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("stacks"), list):
            stacks_list = payload["stacks"]
        else:
            stacks_list = [payload]
    else:
        return []

    pr_sets: list[set[int]] = []
    for entry in stacks_list:
        if not isinstance(entry, dict):
            continue
        prs = entry.get("pull_requests")
        if not isinstance(prs, list):
            continue
        nums = {
            pr["number"]
            for pr in prs
            if isinstance(pr, dict) and isinstance(pr.get("number"), int) and not isinstance(pr.get("number"), bool)
        }
        pr_sets.append(nums)
    return pr_sets


def _push_release_refs(
    worktree: str | Path,
    branch: str,
    approved_sha: str,
    leases: dict[str, str] | None,
    git: GitRunner,
) -> dict[str, Any] | None:
    if leases:
        push_cmd = ["push", "--atomic", "origin"]
        for lease_branch, lease_sha in leases.items():
            push_cmd.append(f"--force-with-lease=refs/heads/{lease_branch}:{lease_sha}")
        for lease_branch in leases:
            push_cmd.append(f"refs/heads/{lease_branch}:refs/heads/{lease_branch}")
        push_res = git(push_cmd, worktree)
        if push_res.returncode != 0:
            return {
                "status": "HALT",
                "reason": "push_failed",
                "error": _proc_error(push_res, "git push --atomic failed"),
            }
        return None

    ls_res = git(["ls-remote", "origin", f"refs/heads/{branch}"], worktree)
    if ls_res.returncode != 0:
        return {
            "status": "HALT",
            "reason": "ls_remote_failed",
            "error": _proc_error(ls_res, "git ls-remote failed"),
        }
    remote_sha = ""
    for line in ls_res.stdout.splitlines():
        parts = line.strip().split()
        if parts:
            remote_sha = parts[0]
            break
    if remote_sha:
        fetch_res = git(["fetch", "origin", branch], worktree)
        if fetch_res.returncode != 0:
            return {
                "status": "HALT",
                "reason": "fetch_branch_failed",
                "error": _proc_error(fetch_res, f"git fetch origin {branch} failed"),
            }
        cherry_res = git(["cherry", approved_sha, remote_sha], worktree)
        if cherry_res.returncode != 0:
            return {
                "status": "HALT",
                "reason": "git_cherry_failed",
                "error": _proc_error(cherry_res, "git cherry failed"),
            }
        unintegrated = [
            line.strip()
            for line in cherry_res.stdout.splitlines()
            if line.startswith("+")
        ]
        if unintegrated:
            return {
                "status": "HALT",
                "reason": "remote_has_unintegrated_commits",
                "remote_sha": remote_sha,
                "approved_sha": approved_sha,
                "unintegrated": unintegrated,
            }

    push_res = git(
        [
            "push",
            f"--force-with-lease=refs/heads/{branch}:{remote_sha}",
            "origin",
            f"{approved_sha}:refs/heads/{branch}",
        ],
        worktree,
    )
    if push_res.returncode != 0:
        return {
            "status": "HALT",
            "reason": "push_failed",
            "error": _proc_error(push_res, "git push failed"),
        }
    return None


def _create_or_edit_pr(
    worktree: str | Path,
    branch: str,
    target: str,
    approved_sha: str,
    title: str,
    body: str,
    draft_dir: Path,
    *,
    pr_is_open: bool,
    unattended: bool,
    gh: GhRunner,
) -> dict[str, Any] | None:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=draft_dir,
            prefix=".pr-body-",
            suffix=".md",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(body)
            fh.flush()

        if pr_is_open:
            pr_res = gh(
                ["pr", "edit", branch, "--title", title, "--body-file", str(tmp_path)],
                worktree,
            )
        else:
            create_cmd = [
                "pr",
                "create",
                "--base",
                target,
                "--head",
                branch,
                "--title",
                title,
                "--body-file",
                str(tmp_path),
            ]
            if unattended:
                create_cmd.append("--draft")
            # Enforce --draft programmatically before invoking gh in unattended runs.
            if unattended and "--draft" not in create_cmd:
                raise ControlPlaneError("Unattended release requires --draft on gh pr create")
            pr_res = gh(create_cmd, worktree)

        if pr_res.returncode != 0:
            return {
                "status": "PUSHED",
                "approved_sha": approved_sha,
                "title": title,
                "body": body,
                "error": _proc_error(pr_res, "gh pr create/edit failed"),
            }
        return None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _link_stack(
    worktree: str | Path,
    trunk: str,
    unmerged_prs: list[int],
    parent_pr: int,
    current_pr: int,
    gh: GhRunner,
) -> dict[str, Any] | None:
    lookup_res = gh(["api", f"repos/{{owner}}/{{repo}}/stacks?pull_request={parent_pr}"], worktree)
    if lookup_res.returncode != 0:
        return {
            "status": "HALT",
            "reason": "stack_link_failed",
            "error": _proc_error(lookup_res, "gh api stacks lookup failed"),
        }
    try:
        stacks = json.loads(lookup_res.stdout)
        stack_number = stacks[0]["number"] if stacks else None
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        return {
            "status": "HALT",
            "reason": "stack_link_failed",
            "error": f"gh api stacks lookup returned an invalid response: {exc!r}",
        }

    if stack_number is not None:
        # Listing PRs is rejected once a lower one has merged; appending by stack number is not.
        link_args = [str(stack_number), str(current_pr)]
    else:
        link_args = ["--base", trunk, *dict.fromkeys(str(num) for num in (*unmerged_prs, current_pr))]
    link_res = gh(["stack", "link", *link_args], worktree)
    if link_res.returncode != 0:
        return {
            "status": "HALT",
            "reason": "stack_link_failed",
            "error": _proc_error(link_res, "gh stack link failed"),
        }
    return None


def _verify_released_pr(
    worktree: str | Path,
    branch: str,
    target: str,
    approved_sha: str,
    *,
    unattended: bool,
    leases: dict[str, str] | None,
    upper_prs: dict[str, int] | None,
    linked: bool,
    parent_pr: int | None,
    git: GitRunner,
    gh: GhRunner,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    verify_res = gh(
        ["pr", "view", branch, "--json", "number,state,baseRefName,headRefOid,isDraft,url"],
        worktree,
    )
    if verify_res.returncode != 0 or not verify_res.stdout.strip():
        return None, {
            "status": "HALT",
            "reason": "release_check_failed",
            "error": _proc_error(verify_res, "post-release gh pr view failed"),
        }
    verified = json.loads(verify_res.stdout)
    if (
        verified.get("state") != "OPEN"
        or verified.get("baseRefName") != target
        or verified.get("headRefOid") != approved_sha
    ):
        return None, {
            "status": "HALT",
            "reason": "release_check_mismatch",
            "expected": {"state": "OPEN", "baseRefName": target, "headRefOid": approved_sha},
            "actual": verified,
        }

    if unattended and verified.get("isDraft") is not True:
        pr_num = verified.get("number")
        return None, {
            "status": "HALT",
            "reason": "pr_not_draft",
            "pr_number": pr_num,
            "message": (
                f"Pull request #{pr_num} was not opened as a draft; "
                f"run `gh pr ready --undo {pr_num}` and re-invoke."
            ),
        }

    if leases:
        for lease_branch in leases:
            if lease_branch == branch:
                continue
            ref_arg = str(upper_prs[lease_branch]) if (upper_prs and lease_branch in upper_prs) else lease_branch
            up_res = gh(["pr", "view", ref_arg, "--json", "headRefOid"], worktree)
            if up_res.returncode != 0 or not up_res.stdout.strip():
                return None, {
                    "status": "HALT",
                    "reason": "upper_pr_check_failed",
                    "layer": lease_branch,
                    "error": _proc_error(up_res, f"gh pr view {ref_arg} failed"),
                }
            up_data = json.loads(up_res.stdout)
            expected_tip = _rev_parse(worktree, f"refs/heads/{lease_branch}", git)
            if up_data.get("headRefOid") != expected_tip:
                return None, {
                    "status": "HALT",
                    "reason": "upper_pr_head_mismatch",
                    "layer": lease_branch,
                    "expected_sha": expected_tip,
                    "actual_sha": up_data.get("headRefOid"),
                }

    if linked:
        pr_num = verified.get("number")
        stacks_res = gh(["api", f"repos/{{owner}}/{{repo}}/stacks?pull_request={pr_num}"], worktree)
        if stacks_res.returncode != 0 or not stacks_res.stdout.strip():
            return None, {
                "status": "HALT",
                "reason": "stack_membership_failed",
                "pr_number": pr_num,
                "error": _proc_error(stacks_res, "gh api stacks check failed"),
            }
        pr_sets = _extract_stack_pr_sets(json.loads(stacks_res.stdout))
        required = {pr_num}
        if parent_pr is not None:
            required.add(parent_pr)
        if not any(required <= pr_set for pr_set in pr_sets):
            return None, {
                "status": "HALT",
                "reason": "stack_membership_failed",
                "pr_number": pr_num,
                "parent_pr": parent_pr,
                "error": f"PR #{pr_num} (and parent #{parent_pr}) not found together in GitHub stack response",
            }

    return verified, None


def run_release(
    worktree: str | Path,
    branch: str,
    target: str,
    approved_sha: str,
    draft_path: str | Path,
    *,
    trunk: str | None = None,
    target_is_layer: bool = False,
    unattended: bool | None = None,
    state_root: str | Path | None = None,
    stack_name: str | None = None,
    leases: dict[str, str] | None = None,
    upper_prs: dict[str, int] | None = None,
    unmerged_prs: list[int] | None = None,
    parent_pr: int | None = None,
    push_only: bool = False,
    skip_text_check: bool = False,
    git_runner: GitRunner | None = None,
    gh_runner: GhRunner | None = None,
) -> dict[str, Any]:
    """Execute deterministic git push, PR create/edit (with pre-creation --draft), link, and verification."""
    validate_branch_name(branch)
    validate_branch_name(target)
    if trunk is not None:
        validate_branch_name(trunk)
    if not isinstance(approved_sha, str) or not SHA40_RE.match(approved_sha):
        raise ValueError(f"approved_sha must be a 40-hex SHA, got {approved_sha!r}")

    git = git_runner or default_git_runner
    gh = gh_runner or default_gh_runner

    draft_file = Path(draft_path)
    if not draft_file.is_file():
        raise FileNotFoundError(f"pr-draft.md not found: {draft_file}")
    parsed = parse_pr_draft(draft_file.read_text(encoding="utf-8"))
    if not parsed["envelope_ok"]:
        return {
            "status": "HALT",
            "reason": "draft_invalid",
            "errors": parsed["envelope_errors"],
        }
    if parsed["branch_tip"] != approved_sha:
        return {
            "status": "HALT",
            "reason": "draft_tip_mismatch",
            "draft_tip": parsed["branch_tip"],
            "approved_sha": approved_sha,
        }
    title: str = parsed["title"]
    body: str = parsed["body"]

    cur_branch = _current_branch(worktree, git)
    cur_head = _rev_parse(worktree, "HEAD", git)
    if cur_branch != branch or cur_head != approved_sha:
        return {
            "status": "HALT",
            "reason": "head_mismatch",
            "expected_branch": branch,
            "actual_branch": cur_branch,
            "expected_sha": approved_sha,
            "actual_sha": cur_head,
        }

    loaded_stack: dict[str, Any] | None = None
    if stack_name is not None and state_root is not None:
        loaded_stack = load_stack(state_root, stack_name)
    if unattended is not None:
        effective_unattended = bool(unattended)
    elif loaded_stack is not None:
        effective_unattended = bool(loaded_stack.get("unattended", False))
    else:
        effective_unattended = False

    effective_trunk = trunk or (loaded_stack.get("trunk") if loaded_stack else None)

    view_res = gh(
        [
            "pr",
            "view",
            branch,
            "--json",
            "number,state,baseRefName,headRefOid,title,body,isDraft,url",
        ],
        worktree,
    )
    existing_pr: dict[str, Any] | None = None
    if view_res.returncode == 0 and view_res.stdout.strip():
        existing_pr = json.loads(view_res.stdout)

    if existing_pr and existing_pr.get("state") == "MERGED" and existing_pr.get("headRefOid") == approved_sha:
        return {
            "status": "ALREADY_MERGED",
            "pr_number": existing_pr.get("number"),
            "url": existing_pr.get("url"),
            "approved_sha": approved_sha,
        }

    if target_is_layer and (not unmerged_prs or parent_pr is None):
        return {
            "status": "HALT",
            "reason": "missing_stack_prs",
            "error": (
                f"Cannot link {branch} as a stack: the pull request for {target} is merged or closed, "
                "or a lower layer has no recorded pull request number. "
                "Record a missing number with `ctl.py stack update --layers-json`."
            ),
        }

    pr_is_open = bool(existing_pr and existing_pr.get("state") == "OPEN")
    if pr_is_open and not target_is_layer and existing_pr.get("baseRefName") != target:  # type: ignore[union-attr]
        return {
            "status": "HALT",
            "reason": "wrong_pr_base",
            "expected_base": target,
            "actual_base": existing_pr.get("baseRefName"),  # type: ignore[union-attr]
        }

    pr_at_tip = pr_is_open and existing_pr.get("headRefOid") == approved_sha  # type: ignore[union-attr]
    text_matches = skip_text_check or (
        pr_is_open
        and normalize_pr_text(str(existing_pr.get("title", ""))) == normalize_pr_text(title)  # type: ignore[union-attr]
        and normalize_pr_text(str(existing_pr.get("body", ""))) == normalize_pr_text(body)  # type: ignore[union-attr]
    )

    upper_needs_push = False
    if leases:
        for lease_branch, lease_sha in leases.items():
            validate_branch_name(lease_branch)
            if _rev_parse(worktree, f"refs/heads/{lease_branch}", git) != lease_sha:
                upper_needs_push = True
                break

    skip_push_and_edit = pr_at_tip and text_matches and not upper_needs_push

    if not skip_push_and_edit:
        push_halt = _push_release_refs(worktree, branch, approved_sha, leases, git)
        if push_halt is not None:
            return push_halt

    if push_only:
        return {
            "status": "PUSHED",
            "approved_sha": approved_sha,
            "title": title,
            "body": body,
        }

    if not skip_push_and_edit:
        pr_fallback = _create_or_edit_pr(
            worktree,
            branch,
            target,
            approved_sha,
            title,
            body,
            draft_file.parent,
            pr_is_open=pr_is_open,
            unattended=effective_unattended,
            gh=gh,
        )
        if pr_fallback is not None:
            return pr_fallback

    linked = False
    if target_is_layer:
        if not effective_trunk:
            return {
                "status": "HALT",
                "reason": "missing_trunk_for_stack_link",
                "error": "trunk is required to run gh stack link",
            }
        current_pr_num = existing_pr.get("number") if pr_is_open and existing_pr else None
        if current_pr_num is None:
            pre_link_res = gh(["pr", "view", branch, "--json", "number"], worktree)
            if pre_link_res.returncode != 0 or not pre_link_res.stdout.strip():
                return {
                    "status": "HALT",
                    "reason": "release_check_failed",
                    "error": _proc_error(pre_link_res, "pre-link gh pr view failed"),
                }
            try:
                pre_link_data = json.loads(pre_link_res.stdout)
            except json.JSONDecodeError as exc:
                return {
                    "status": "HALT",
                    "reason": "release_check_failed",
                    "error": f"pre-link gh pr view returned invalid JSON: {exc}",
                }
            current_pr_num = pre_link_data.get("number") if isinstance(pre_link_data, dict) else None
            if current_pr_num is None:
                return {
                    "status": "HALT",
                    "reason": "release_check_failed",
                    "error": "pre-link gh pr view missing PR number",
                }
        link_halt = _link_stack(worktree, effective_trunk, unmerged_prs, parent_pr, current_pr_num, gh)
        if link_halt is not None:
            return link_halt
        linked = True

    verified, verify_halt = _verify_released_pr(
        worktree,
        branch,
        target,
        approved_sha,
        unattended=effective_unattended,
        leases=leases,
        upper_prs=upper_prs,
        linked=linked,
        parent_pr=parent_pr,
        git=git,
        gh=gh,
    )
    if verify_halt is not None:
        return verify_halt

    assert verified is not None
    return {
        "status": "OK",
        "pr_number": verified.get("number"),
        "url": verified.get("url"),
        "base": verified.get("baseRefName"),
        "head_sha": verified.get("headRefOid"),
        "is_draft": verified.get("isDraft"),
        "unattended": effective_unattended,
        "skipped_push_and_edit": skip_push_and_edit,
    }
