"""Read-only status inspection for orchestrate stacks, provisional runs, and archives."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from budgets import check_budgets
from lock import lock_status
from paths import (
    ControlPlaneError,
    archive_root,
    branch_dir,
    parse_utc,
    stack_dir,
    stacks_root,
    utc_now,
    validate_stack_name,
)
from state import is_provisional_unattended, load_stack, load_state


def _layer_detail(state_root: Path, layer: dict[str, Any]) -> dict[str, Any]:
    branch = layer["branch"]
    detail: dict[str, Any] = {
        "index": layer["index"],
        "branch": branch,
        "status": layer["status"],
        "pr": layer.get("pr"),
        "scope": layer.get("scope"),
        "state": None,
    }
    state_path = branch_dir(state_root, branch) / "state.json"
    if state_path.is_file():
        st = load_state(state_root, branch)
        detail["state"] = {
            "phase": st["lifecycle"]["phase"],
            "pass": st["lifecycle"]["pass"],
            "blocked_from": st["lifecycle"]["blocked_from"],
            "gates": dict(st["gates"]),
            "retries": dict(st["retries"]),
            "last_verdict": st["artifacts"]["last_verdict"],
            "approved_sha": st["artifacts"]["approved_sha"],
            "updated_at": st["updated_at"],
        }
    return detail


def _single_stack_status(
    state_root: Path,
    stack_name: str,
    *,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    validate_stack_name(stack_name)
    stack = load_stack(state_root, stack_name)
    s_dir = stack_dir(state_root, stack_name)
    return {
        "status": "OK",
        "mode": "stack",
        "stack_name": stack_name,
        "phase": stack["phase"],
        "trunk": stack["trunk"],
        "unattended": bool(stack.get("unattended")),
        "blocked": stack.get("blocked"),
        "active_layer_index": stack.get("active_layer_index"),
        "updated_at": stack["updated_at"],
        "lock": lock_status(s_dir, now=now),
        "budgets": check_budgets(stack, now=now),
        "layers": [_layer_detail(state_root, lyr) for lyr in stack.get("layers", [])],
    }


def get_status(
    state_root: str | Path,
    *,
    stack_name: str | None = None,
    current_branch: str | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Strictly read-only status report for one stack or all stacks under state_root."""
    root = Path(state_root).resolve()
    if stack_name is not None:
        return _single_stack_status(root, stack_name, now=now)

    now_dt = parse_utc(utc_now(now))
    s_root = stacks_root(root)
    stacks_list: list[dict[str, Any]] = []
    provisionals: list[dict[str, Any]] = []

    if s_root.is_dir():
        for entry in sorted(s_root.iterdir()):
            if not entry.is_dir():
                continue
            if entry.name.startswith(".start."):
                mtime = datetime.fromtimestamp(entry.stat().st_mtime, tz=timezone.utc)
                age_seconds = max(0, int((now_dt - mtime).total_seconds()))
                provisionals.append(
                    {
                        "name": entry.name,
                        "path": str(entry),
                        "unattended": is_provisional_unattended(entry),
                        "age_seconds": age_seconds,
                    }
                )
                continue
            if not (entry / "stack.json").is_file():
                continue
            try:
                validate_stack_name(entry.name)
                st = load_stack(root, entry.name)
            except ControlPlaneError:
                continue
            layers = st.get("layers", [])
            matches_branch = bool(
                current_branch and any(lyr.get("branch") == current_branch for lyr in layers)
            )
            stacks_list.append(
                {
                    "stack_name": entry.name,
                    "phase": st["phase"],
                    "unattended": bool(st.get("unattended")),
                    "blocked": st.get("blocked"),
                    "layer_count": len(layers),
                    "active_layer_index": st.get("active_layer_index"),
                    "matches_current_branch": matches_branch,
                    "lock": lock_status(entry, now=now),
                    "budgets": check_budgets(st, now=now),
                    "updated_at": st["updated_at"],
                }
            )

    arch_root = archive_root(root)
    archive_count = (
        sum(1 for entry in arch_root.iterdir() if entry.is_dir())
        if arch_root.is_dir()
        else 0
    )

    return {
        "status": "OK",
        "mode": "overview",
        "state_root": str(root),
        "current_branch": current_branch,
        "stacks": stacks_list,
        "provisionals": provisionals,
        "archive_count": archive_count,
    }


def format_status_text(payload: dict[str, Any]) -> str:
    """Format get_status() output into a concise human-readable summary."""
    if payload.get("mode") == "stack":
        mode_label = "unattended" if payload.get("unattended") else "attended"
        lock_info = payload["lock"]
        lock_label = (
            f"locked ({'stale: ' + str(lock_info['stale_reason']) if lock_info['stale'] else 'active'})"
            if lock_info["locked"]
            else "unlocked"
        )
        budgets = payload["budgets"]
        counters = budgets["counters"]
        limits = budgets["limits"]
        lines = [
            f"Stack: {payload['stack_name']} ({payload['phase']}, {mode_label})",
            f"Lock: {lock_label}",
            (
                f"Budgets: {counters['dispatches_in_run']}/{limits['max_dispatches_per_run']} run dispatches, "
                f"{budgets['elapsed_minutes']}/{limits['max_wall_clock_minutes']} min"
            ),
        ]
        if payload.get("blocked"):
            lines.append(f"Blocked: {payload['blocked']}")
        lines.append("Layers:")
        for lyr in payload.get("layers", []):
            pr_part = f" PR#{lyr['pr']}" if lyr.get("pr") else ""
            st = lyr.get("state")
            if st:
                state_part = (
                    f" | {st['phase']} (pass={st['pass']}, "
                    f"retries={st['retries']['count']}/{st['retries']['max_allowed']}, "
                    f"verdict={st['last_verdict'] or '-'})"
                )
            else:
                state_part = ""
            lines.append(f"  [{lyr['index']}] {lyr['branch']} ({lyr['status']}{pr_part}){state_part}")
        return "\n".join(lines)

    lines = [f"State root: {payload.get('state_root')}"]
    stacks = payload.get("stacks", [])
    if not stacks:
        lines.append("Active stacks: none")
    else:
        lines.append(f"Active stacks ({len(stacks)}):")
        for item in stacks:
            marker = "*" if item.get("matches_current_branch") else " "
            mode_label = "unattended" if item.get("unattended") else "attended"
            lock_label = "locked" if item["lock"]["locked"] else "unlocked"
            lines.append(
                f" {marker} {item['stack_name']}: {item['phase']} ({mode_label}, {lock_label}, "
                f"{item['layer_count']} layers)"
            )
    provisionals = payload.get("provisionals", [])
    if provisionals:
        lines.append(f"Provisional runs ({len(provisionals)}):")
        for prov in provisionals:
            mode_label = "unattended" if prov.get("unattended") else "attended"
            lines.append(f"   {prov['name']} ({mode_label}, age {prov['age_seconds']}s)")
    lines.append(f"Archived runs: {payload.get('archive_count', 0)}")
    return "\n".join(lines)
