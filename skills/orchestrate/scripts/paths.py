"""Path resolution, input validation, and atomic I/O for orchestrate control plane."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STACK_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
RESERVED_NAMES = frozenset({"stacks", "archive"})
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


class ControlPlaneError(Exception):
    """Base error for orchestrate control-plane operations."""


class PathValidationError(ControlPlaneError):
    """Raised when a stack name, branch name, or state path is invalid or unsafe."""


def utc_now(now: datetime | str | None = None) -> str:
    """Return an ISO-8601 UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)."""
    if now is None:
        dt = datetime.now(timezone.utc)
    elif isinstance(now, str):
        dt = parse_utc(now)
    elif isinstance(now, datetime):
        dt = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
    else:
        raise TypeError(f"Unsupported timestamp type: {type(now).__name__}")
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(ts: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into an aware UTC datetime."""
    if not isinstance(ts, str) or not ts.strip():
        raise ValueError("Timestamp must be a non-empty string")
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_git_common_dir(worktree: str | Path | None = None) -> str:
    """Return the absolute git common directory for the given worktree."""
    cmd = ["git"]
    if worktree is not None:
        cmd.extend(["-C", str(worktree)])
    cmd.extend(["rev-parse", "--path-format=absolute", "--git-common-dir"])
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        err = result.stderr.strip() or result.stdout.strip() or "git rev-parse failed"
        raise PathValidationError(f"Could not determine git common dir: {err}")
    common = result.stdout.strip()
    if not common:
        raise PathValidationError("git rev-parse --git-common-dir returned empty output")
    return str(Path(common).resolve())


def resolve_state_root(
    worktree: str | Path | None = None,
    state_root: str | Path | None = None,
) -> Path:
    """Resolve S = ~/.agent-workflows/<repo> or an explicit state root."""
    if state_root is not None:
        return Path(state_root).expanduser().resolve()
    common = get_git_common_dir(worktree=worktree)
    repo_name = Path(common).parent.name
    if not repo_name:
        raise PathValidationError(f"Could not derive repository name from {common}")
    return (Path.home() / ".agent-workflows" / repo_name).resolve()


def validate_stack_name(name: str) -> str:
    """Validate a stack name against ^[a-z0-9][a-z0-9-]{0,39}$ and reserved names."""
    if not isinstance(name, str) or not name:
        raise PathValidationError("Stack name must be a non-empty string")
    if name in RESERVED_NAMES or name.startswith(".start."):
        raise PathValidationError(f"Reserved or provisional stack name: {name!r}")
    if not STACK_NAME_RE.match(name):
        raise PathValidationError(
            f"Invalid stack name {name!r}: must match ^[a-z0-9][a-z0-9-]{{0,39}}$"
        )
    return name


def validate_branch_name(branch: str) -> str:
    """Validate a branch name for safe use as a nested path under S."""
    if not isinstance(branch, str) or not branch:
        raise PathValidationError("Branch name must be a non-empty string")
    if "\x00" in branch or "\\" in branch:
        raise PathValidationError(f"Invalid characters in branch name: {branch!r}")
    if branch.startswith("/") or branch.endswith("/"):
        raise PathValidationError(f"Branch name must not start or end with '/': {branch!r}")
    if branch in RESERVED_NAMES or branch.startswith("stacks/") or branch.startswith("archive/"):
        raise PathValidationError(f"Reserved branch path prefix: {branch!r}")
    segments = branch.split("/")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise PathValidationError(f"Invalid path segment {seg!r} in branch name: {branch!r}")
    return branch


def _assert_contained(path: Path, parent: Path) -> Path:
    resolved_parent = parent.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_parent) or resolved_path == resolved_parent:
        raise PathValidationError(f"Path {path} escapes allowed root {resolved_parent}")
    return resolved_path


def stacks_root(state_root: str | Path) -> Path:
    return Path(state_root).resolve() / "stacks"


def archive_root(state_root: str | Path) -> Path:
    return Path(state_root).resolve() / "archive"


def stack_dir(state_root: str | Path, name: str) -> Path:
    validate_stack_name(name)
    s_root = stacks_root(state_root)
    candidate = s_root / name
    resolved = _assert_contained(candidate, s_root)
    if resolved.parent != s_root.resolve():
        raise PathValidationError(f"Stack path must be a direct child of {s_root}")
    return resolved


def branch_dir(state_root: str | Path, branch: str) -> Path:
    validate_branch_name(branch)
    root = Path(state_root).resolve()
    candidate = root.joinpath(*branch.split("/"))
    return _assert_contained(candidate, root)


def validate_provisional_path(state_root: str | Path, raw_path: str | Path) -> Path:
    """Resolve and validate a provisional S/stacks/.start.* directory path."""
    if not raw_path or (isinstance(raw_path, str) and "\x00" in raw_path):
        raise PathValidationError("Provisional path must be non-empty")
    s_root = stacks_root(state_root).resolve()
    p = Path(raw_path)
    candidate = p if p.is_absolute() else (s_root / p)
    resolved = candidate.resolve()
    if not resolved.is_relative_to(s_root) or resolved.parent != s_root:
        raise PathValidationError(
            f"Provisional path {raw_path!r} must resolve to a direct child of {s_root}"
        )
    if not resolved.name.startswith(".start.") or resolved.name == ".start.":
        raise PathValidationError(
            f"Provisional path {raw_path!r} must start with '.start.'"
        )
    if (resolved / "stack.json").exists():
        raise PathValidationError(
            f"Provisional path {resolved} already contains stack.json"
        )
    return resolved


def atomic_write_text(path: str | Path, text: str) -> None:
    """Atomically write UTF-8 text to path via temp file + fsync + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def atomic_write_json(path: str | Path, data: Any) -> None:
    """Atomically write formatted JSON to path."""
    payload = json.dumps(data, indent=2) + "\n"
    atomic_write_text(path, payload)


def append_line(path: str | Path, line: str) -> None:
    """Append a single line to an append-only log file (e.g. roadblocks.md)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(line.rstrip("\n") + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def append_decision(
    path: str | Path,
    touchpoint: str,
    branch: str | None,
    reply: str,
    ruling: str,
    reason: str,
    cost_if_wrong: str,
    *,
    now: datetime | str | None = None,
) -> None:
    """Append a formatted Decisions entry to decisions.md."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    branch_label = branch if branch else "-"
    entry = (
        f"## {utc_now(now)} {touchpoint} {branch_label}\n"
        f"Reply: {reply}\n"
        f"Ruling: {ruling}\n"
        f"Reason: {reason}\n"
        f"Cost if wrong: {cost_if_wrong}\n"
    )
    needs_leading_newline = target.exists() and target.stat().st_size > 0
    with open(target, "a", encoding="utf-8") as fh:
        if needs_leading_newline:
            fh.write("\n")
        fh.write(entry)
        fh.flush()
        os.fsync(fh.fileno())
