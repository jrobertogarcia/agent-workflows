"""Archive completed or abandoned stacks into S/archive/."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from paths import (
    archive_root,
    branch_dir,
    parse_utc,
    stack_dir,
    stacks_root,
    utc_now,
    validate_stack_name,
)
from state import load_stack


def _prune_empty_parents(path: Path, state_root: Path) -> None:
    root = state_root.resolve()
    protected = {root, stacks_root(root).resolve(), archive_root(root).resolve()}
    current = path.resolve()
    while current not in protected and current.is_relative_to(root):
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _allocate_archive_dir(arch_root: Path, ts_compact: str, stack_name: str) -> Path:
    arch_root.mkdir(parents=True, exist_ok=True)
    base_name = f"{ts_compact}-{stack_name}"
    candidate = arch_root / base_name
    suffix = 1
    while candidate.exists():
        candidate = arch_root / f"{base_name}-{suffix}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def archive_stack(
    state_root: str | Path,
    stack_name: str,
    *,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Move S/stacks/<name>/ and its layer branch dirs into S/archive/<ts>-<name>/."""
    validate_stack_name(stack_name)
    root = Path(state_root).resolve()
    stack = load_stack(root, stack_name)
    src_stack = stack_dir(root, stack_name)

    ts_compact = parse_utc(utc_now(now)).strftime("%Y%m%dT%H%M%SZ")
    dest = _allocate_archive_dir(archive_root(root), ts_compact, stack_name)

    dst_stack = dest / "stack"
    shutil.move(str(src_stack), str(dst_stack))

    archived_lock = dst_stack / ".lock"
    if archived_lock.exists():
        archived_lock.unlink()

    archived_branches: list[str] = []
    for layer in stack.get("layers", []):
        branch = layer["branch"]
        src_branch = branch_dir(root, branch)
        if src_branch.exists():
            dst_branch = dest / "branches" / Path(*branch.split("/"))
            dst_branch.parent.mkdir(parents=True, exist_ok=True)
            parent_before_move = src_branch.parent
            shutil.move(str(src_branch), str(dst_branch))
            _prune_empty_parents(parent_before_move, root)
            archived_branches.append(branch)

    return {
        "status": "OK",
        "stack_name": stack_name,
        "archive_dir": str(dest),
        "archived_branches": archived_branches,
    }
