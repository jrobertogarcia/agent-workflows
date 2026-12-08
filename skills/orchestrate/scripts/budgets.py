"""Persisted dispatch/wall-clock budgets and loop counters for orchestrate."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from paths import parse_utc, utc_now
from state import (
    DEFAULT_BUDGETS,
    load_stack,
    load_state,
    migrate_stack,
    save_stack,
    save_state,
)

LOOP_COUNTERS = ("plan_redispatch", "close_out_reinventory", "story_rerun")


def _resolve_layer_branch(stack: dict[str, Any], branch: str | None) -> str | None:
    if branch is not None:
        return branch
    idx = stack.get("active_layer_index")
    layers = stack.get("layers") or []
    if isinstance(idx, int) and 0 <= idx < len(layers):
        return layers[idx].get("branch")
    return None


def check_budgets(
    stack: dict[str, Any],
    *,
    branch: str | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Evaluate persisted dispatch and wall-clock budgets against configured limits."""
    migrated = migrate_stack(stack)
    budgets = migrated["budgets"]

    max_layer = int(budgets.get("max_dispatches_per_layer", DEFAULT_BUDGETS["max_dispatches_per_layer"]))
    max_run = int(budgets.get("max_dispatches_per_run", DEFAULT_BUDGETS["max_dispatches_per_run"]))
    max_wall = int(budgets.get("max_wall_clock_minutes", DEFAULT_BUDGETS["max_wall_clock_minutes"]))
    dispatches_in_run = int(budgets.get("dispatches_in_run", 0))
    by_layer: dict[str, int] = dict(budgets.get("dispatches_by_layer") or {})
    run_started_at: str | None = budgets.get("run_started_at")

    effective_branch = _resolve_layer_branch(migrated, branch)
    layer_count = int(by_layer.get(effective_branch, 0)) if effective_branch else 0

    elapsed_minutes = 0.0
    if run_started_at:
        start_dt = parse_utc(run_started_at)
        now_dt = parse_utc(utc_now(now))
        elapsed_minutes = max(0.0, (now_dt - start_dt).total_seconds() / 60.0)

    breached: list[str] = []
    if dispatches_in_run >= max_run:
        breached.append("max_dispatches_per_run")
    if effective_branch is not None and layer_count >= max_layer:
        breached.append("max_dispatches_per_layer")
    if elapsed_minutes >= max_wall:
        breached.append("max_wall_clock_minutes")

    return {
        "status": "OK" if not breached else "BUDGET_EXCEEDED",
        "ok": len(breached) == 0,
        "unattended": bool(migrated.get("unattended")),
        "breached": breached,
        "branch": effective_branch,
        "counters": {
            "dispatches_in_run": dispatches_in_run,
            "dispatches_for_layer": layer_count,
            "dispatches_by_layer": by_layer,
            "run_started_at": run_started_at,
        },
        "limits": {
            "max_dispatches_per_layer": max_layer,
            "max_dispatches_per_run": max_run,
            "max_wall_clock_minutes": max_wall,
        },
        "elapsed_minutes": round(elapsed_minutes, 3),
    }


def record_dispatch(
    state_root: str | Path,
    stack_name: str,
    *,
    branch: str | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Atomically record one worker dispatch and return updated budget status."""
    stack = load_stack(state_root, stack_name)
    budgets = stack["budgets"]
    ts = utc_now(now)
    if budgets.get("run_started_at") is None:
        budgets["run_started_at"] = ts
    budgets["dispatches_in_run"] = int(budgets.get("dispatches_in_run", 0)) + 1

    effective_branch = _resolve_layer_branch(stack, branch)
    if effective_branch is not None:
        by_layer = budgets.setdefault("dispatches_by_layer", {})
        by_layer[effective_branch] = int(by_layer.get(effective_branch, 0)) + 1

    saved = save_stack(state_root, stack_name, stack, now=ts)
    return check_budgets(saved, branch=effective_branch, now=ts)


def reset_budgets(
    state_root: str | Path,
    stack_name: str,
    *,
    reset_clock: bool = True,
    reset_counts: bool = True,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Atomically reset budget clock and/or dispatch counters."""
    stack = load_stack(state_root, stack_name)
    budgets = stack["budgets"]
    if reset_clock:
        budgets["run_started_at"] = None
    if reset_counts:
        budgets["dispatches_in_run"] = 0
        budgets["dispatches_by_layer"] = {}
    saved = save_stack(state_root, stack_name, stack, now=now)
    return check_budgets(saved, now=now)


def _validate_loop_args(
    counter: str,
    stack_name: str | None,
    branch: str | None,
) -> None:
    if counter not in LOOP_COUNTERS:
        raise ValueError(f"Unknown loop counter {counter!r}; expected one of {LOOP_COUNTERS}")
    if counter == "plan_redispatch":
        if not branch:
            raise ValueError("plan_redispatch requires branch")
    else:
        if not stack_name:
            raise ValueError(f"{counter} requires stack_name")


def get_loop_counter(
    state_root: str | Path,
    *,
    counter: str,
    stack_name: str | None = None,
    branch: str | None = None,
    cap: int = 1,
) -> dict[str, Any]:
    """Read a persisted loop counter without mutating state."""
    _validate_loop_args(counter, stack_name, branch)
    if counter == "plan_redispatch":
        assert branch is not None
        state = load_state(state_root, branch)
        count = int(state["loop_counters"]["plan_redispatch_count"])
        return {
            "status": "OK" if count <= cap else "BUDGET_EXCEEDED",
            "counter": counter,
            "branch": branch,
            "count": count,
            "cap": cap,
            "at_cap": count >= cap,
            "exceeded": count > cap,
            "ok": count <= cap,
        }

    assert stack_name is not None
    stack = load_stack(state_root, stack_name)
    lc = stack["loop_counters"]
    if counter == "close_out_reinventory":
        count = int(lc["close_out_reinventory_count"])
        return {
            "status": "OK" if count <= cap else "BUDGET_EXCEEDED",
            "counter": counter,
            "stack_name": stack_name,
            "count": count,
            "cap": cap,
            "at_cap": count >= cap,
            "exceeded": count > cap,
            "ok": count <= cap,
        }

    done = bool(lc["story_rerun_done"])
    count = 1 if done else 0
    return {
        "status": "OK",
        "counter": counter,
        "stack_name": stack_name,
        "done": done,
        "count": count,
        "cap": 1,
        "at_cap": done,
        "exceeded": False,
        "ok": True,
    }


def increment_loop_counter(
    state_root: str | Path,
    *,
    counter: str,
    stack_name: str | None = None,
    branch: str | None = None,
    cap: int = 1,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Atomically increment a persisted loop counter and report cap status."""
    _validate_loop_args(counter, stack_name, branch)
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        raise ValueError("cap must be an integer >= 1")

    if counter == "plan_redispatch":
        assert branch is not None
        state = load_state(state_root, branch)
        count = int(state["loop_counters"]["plan_redispatch_count"]) + 1
        state["loop_counters"]["plan_redispatch_count"] = count
        save_state(state_root, branch, state, now=now)
        exceeded = count > cap
        return {
            "status": "BUDGET_EXCEEDED" if exceeded else "OK",
            "counter": counter,
            "branch": branch,
            "count": count,
            "cap": cap,
            "at_cap": count >= cap,
            "exceeded": exceeded,
            "ok": not exceeded,
        }

    assert stack_name is not None
    stack = load_stack(state_root, stack_name)
    lc = stack["loop_counters"]

    if counter == "close_out_reinventory":
        count = int(lc["close_out_reinventory_count"]) + 1
        lc["close_out_reinventory_count"] = count
        save_stack(state_root, stack_name, stack, now=now)
        exceeded = count > cap
        return {
            "status": "BUDGET_EXCEEDED" if exceeded else "OK",
            "counter": counter,
            "stack_name": stack_name,
            "count": count,
            "cap": cap,
            "at_cap": count >= cap,
            "exceeded": exceeded,
            "ok": not exceeded,
        }

    already_done = bool(lc["story_rerun_done"])
    if not already_done:
        lc["story_rerun_done"] = True
        save_stack(state_root, stack_name, stack, now=now)
    exceeded = already_done
    return {
        "status": "BUDGET_EXCEEDED" if exceeded else "OK",
        "counter": counter,
        "stack_name": stack_name,
        "done": True,
        "count": 2 if already_done else 1,
        "cap": 1,
        "at_cap": True,
        "exceeded": exceeded,
        "ok": not exceeded,
    }


def reset_loop_counter(
    state_root: str | Path,
    *,
    counter: str,
    stack_name: str | None = None,
    branch: str | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Atomically reset a persisted loop counter to its initial value."""
    _validate_loop_args(counter, stack_name, branch)
    if counter == "plan_redispatch":
        assert branch is not None
        state = load_state(state_root, branch)
        state["loop_counters"]["plan_redispatch_count"] = 0
        save_state(state_root, branch, state, now=now)
        return {"status": "OK", "counter": counter, "branch": branch, "count": 0}

    assert stack_name is not None
    stack = load_stack(state_root, stack_name)
    lc = stack["loop_counters"]
    if counter == "close_out_reinventory":
        lc["close_out_reinventory_count"] = 0
        save_stack(state_root, stack_name, stack, now=now)
        return {"status": "OK", "counter": counter, "stack_name": stack_name, "count": 0}

    lc["story_rerun_done"] = False
    save_stack(state_root, stack_name, stack, now=now)
    return {"status": "OK", "counter": counter, "stack_name": stack_name, "done": False, "count": 0}
