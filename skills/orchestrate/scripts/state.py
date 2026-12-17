"""Schema validation, legacy migration, state transitions, and attend downgrade."""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from paths import (
    SHA40_RE,
    ControlPlaneError,
    append_decision,
    atomic_write_json,
    branch_dir,
    parse_utc,
    stack_dir,
    utc_now,
    validate_branch_name,
    validate_provisional_path,
    validate_stack_name,
)

STACK_PHASES = (
    "STACK_DECOMPOSITION",
    "WAITING_SPLIT_APPROVAL",
    "LAYERS",
    "CLOSE_OUT",
    "WAITING_CLOSE_OUT_APPROVAL",
)
LAYER_STATUSES = ("PENDING", "ACTIVE", "RELEASED")
STATE_PHASES = (
    "PLANNING",
    "WAITING_PLAN_APPROVAL",
    "IMPLEMENTING",
    "AUDITING",
    "WAITING_RELEASE_APPROVAL",
    "BLOCKED",
    "RELEASED",
)
PASS_VALUES = ("plan", "fix", "short", "verify")
LEGACY_STATE_KEYS = ("gaps_fix_used", "precut_sha", "pending_step", "active_skill")

DEFAULT_BUDGETS: dict[str, Any] = {
    "max_dispatches_per_layer": 12,
    "max_dispatches_per_run": 30,
    "max_wall_clock_minutes": 90,
    "run_started_at": None,
    "dispatches_in_run": 0,
    "dispatches_by_layer": {},
}
DEFAULT_STACK_LOOP_COUNTERS: dict[str, Any] = {
    "close_out_reinventory_count": 0,
    "story_rerun_done": False,
}
DEFAULT_STATE_LOOP_COUNTERS: dict[str, Any] = {
    "plan_redispatch_count": 0,
}

_UNSET = object()


class SchemaError(ControlPlaneError):
    """Raised when stack.json or state.json fails schema validation."""


class InvariantError(ControlPlaneError):
    """Raised when a requested state transition violates a lifecycle invariant."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_sha(value: Any, field: str, *, allow_none: bool = False) -> None:
    if value is None and allow_none:
        return
    if not isinstance(value, str) or not SHA40_RE.match(value):
        raise SchemaError(f"{field} must be a 40-character lowercase hex SHA, got {value!r}")


def _pass_from_pending_step(pending_step: Any) -> str:
    if pending_step == "A1":
        return "plan"
    if pending_step == "A1-fix":
        return "fix"
    if pending_step in ("A1f", "A2f"):
        return "short"
    return "verify"


def new_stack(
    stack_name: str,
    trunk: str,
    *,
    git_common_dir: str | None = None,
    phase: str = "STACK_DECOMPOSITION",
    unattended: bool = False,
    layers: list[dict[str, Any]] | None = None,
    active_layer_index: int | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Create a new v1 stack.json payload."""
    validate_stack_name(stack_name)
    data: dict[str, Any] = {
        "schema_version": 1,
        "stack_name": stack_name,
        "trunk": trunk,
        "phase": phase,
        "blocked": None,
        "active_layer_index": active_layer_index,
        "layers": copy.deepcopy(layers) if layers is not None else [],
        "budgets": copy.deepcopy(DEFAULT_BUDGETS),
        "loop_counters": copy.deepcopy(DEFAULT_STACK_LOOP_COUNTERS),
        "updated_at": utc_now(now),
    }
    if git_common_dir is not None:
        data["git_common_dir"] = git_common_dir
    if unattended:
        data["unattended"] = True
    validate_stack(data)
    return data


def new_state(
    repo: str,
    branch: str,
    target_branch: str,
    base_sha: str,
    branch_tip_sha: str,
    *,
    phase: str = "PLANNING",
    pass_name: str = "plan",
    max_retries: int = 3,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Create a new v1 state.json payload."""
    data: dict[str, Any] = {
        "schema_version": 1,
        "git_anchor": {
            "repo": repo,
            "branch": branch,
            "target_branch": target_branch,
            "base_sha": base_sha,
            "branch_tip_sha": branch_tip_sha,
        },
        "lifecycle": {
            "phase": phase,
            "pass": pass_name,
            "blocked_from": None,
        },
        "gates": {
            "gate_1_plan_approved": False,
            "gate_2_release_approved": False,
        },
        "retries": {
            "count": 0,
            "max_allowed": max_retries,
        },
        "artifacts": {
            "plan_file": "plan.md",
            "handover_file": "handover.md",
            "roadblocks_file": "roadblocks.md",
            "last_verdict": None,
            "approved_sha": None,
        },
        "loop_counters": copy.deepcopy(DEFAULT_STATE_LOOP_COUNTERS),
        "updated_at": utc_now(now),
    }
    validate_state(data)
    return data


def migrate_state(data: dict[str, Any]) -> dict[str, Any]:
    """Migrate a v1 or legacy state.json dict in-place-safe fashion (returns new dict)."""
    if not isinstance(data, dict):
        raise SchemaError("state.json must be a JSON object")
    out = copy.deepcopy(data)
    version = out.get("schema_version", 1)
    if version != 1:
        raise SchemaError(f"Unsupported state schema_version: {version!r}")
    out["schema_version"] = 1

    lifecycle = out.get("lifecycle")
    legacy_pending = out.get("pending_step")
    if legacy_pending is None and isinstance(lifecycle, dict):
        legacy_pending = lifecycle.get("pending_step")

    for key in LEGACY_STATE_KEYS:
        out.pop(key, None)
        if isinstance(lifecycle, dict):
            lifecycle.pop(key, None)
        artifacts = out.get("artifacts")
        if isinstance(artifacts, dict):
            artifacts.pop(key, None)

    if isinstance(lifecycle, dict):
        if "pass" not in lifecycle or lifecycle["pass"] is None:
            lifecycle["pass"] = _pass_from_pending_step(legacy_pending)
        elif lifecycle["pass"] == "validate":
            lifecycle["pass"] = "verify"

    counters = out.get("loop_counters")
    if counters is None:
        out["loop_counters"] = copy.deepcopy(DEFAULT_STATE_LOOP_COUNTERS)
    elif isinstance(counters, dict):
        for key, default in DEFAULT_STATE_LOOP_COUNTERS.items():
            counters.setdefault(key, default)

    return out


def migrate_stack(data: dict[str, Any]) -> dict[str, Any]:
    """Migrate a v1 stack.json dict, backfilling budgets and loop_counters."""
    if not isinstance(data, dict):
        raise SchemaError("stack.json must be a JSON object")
    out = copy.deepcopy(data)
    version = out.get("schema_version", 1)
    if version != 1:
        raise SchemaError(f"Unsupported stack schema_version: {version!r}")
    out["schema_version"] = 1

    if out.get("phase") == "ANALYSIS":
        out["phase"] = "STACK_DECOMPOSITION"

    budgets = out.get("budgets")
    if budgets is None:
        out["budgets"] = copy.deepcopy(DEFAULT_BUDGETS)
    elif isinstance(budgets, dict):
        for key, default in DEFAULT_BUDGETS.items():
            if key not in budgets:
                budgets[key] = copy.deepcopy(default)

    counters = out.get("loop_counters")
    if counters is None:
        out["loop_counters"] = copy.deepcopy(DEFAULT_STACK_LOOP_COUNTERS)
    elif isinstance(counters, dict):
        for key, default in DEFAULT_STACK_LOOP_COUNTERS.items():
            counters.setdefault(key, default)

    return out


def validate_stack(data: dict[str, Any]) -> None:
    """Validate stack.json structure and invariants."""
    if not isinstance(data, dict):
        raise SchemaError("stack.json must be a JSON object")
    if data.get("schema_version") != 1:
        raise SchemaError(f"stack.json schema_version must be 1, got {data.get('schema_version')!r}")

    validate_stack_name(data.get("stack_name", ""))

    trunk = data.get("trunk")
    if not isinstance(trunk, str) or not trunk.strip():
        raise SchemaError("stack.json trunk must be a non-empty string")

    if "git_common_dir" in data and data["git_common_dir"] is not None:
        if not isinstance(data["git_common_dir"], str) or not data["git_common_dir"].strip():
            raise SchemaError("stack.json git_common_dir must be a non-empty string when set")

    if "unattended" in data and not isinstance(data["unattended"], bool):
        raise SchemaError("stack.json unattended must be a boolean when present")

    phase = data.get("phase")
    if phase not in STACK_PHASES:
        raise SchemaError(f"Invalid stack phase: {phase!r}")

    blocked = data.get("blocked")
    if blocked is not None and (not isinstance(blocked, str) or not blocked.strip()):
        raise SchemaError("stack.json blocked must be null or a non-empty string")

    layers = data.get("layers")
    if not isinstance(layers, list):
        raise SchemaError("stack.json layers must be a list")

    for i, layer in enumerate(layers):
        if not isinstance(layer, dict):
            raise SchemaError(f"layers[{i}] must be an object")
        if not _is_int(layer.get("index")) or layer["index"] < 0:
            raise SchemaError(f"layers[{i}].index must be a non-negative integer")
        validate_branch_name(layer.get("branch", ""))
        scope = layer.get("scope")
        if scope is not None and not isinstance(scope, str):
            raise SchemaError(f"layers[{i}].scope must be a string or null")
        pr = layer.get("pr")
        if pr is not None and (not _is_int(pr) or pr <= 0):
            raise SchemaError(f"layers[{i}].pr must be a positive integer or null")
        if layer.get("status") not in LAYER_STATUSES:
            raise SchemaError(f"layers[{i}].status invalid: {layer.get('status')!r}")

    active_idx = data.get("active_layer_index")
    if active_idx is not None:
        if not _is_int(active_idx):
            raise SchemaError("active_layer_index must be an integer or null")
        if active_idx < 0 or active_idx >= len(layers):
            raise SchemaError(
                f"active_layer_index {active_idx} out of bounds for {len(layers)} layers"
            )

    if "budgets" in data:
        budgets = data["budgets"]
        if not isinstance(budgets, dict):
            raise SchemaError("stack.json budgets must be an object")
        for key in ("max_dispatches_per_layer", "max_dispatches_per_run", "max_wall_clock_minutes"):
            if key in budgets and (not _is_int(budgets[key]) or budgets[key] < 1):
                raise SchemaError(f"budgets.{key} must be an integer >= 1")
        if "dispatches_in_run" in budgets and (
            not _is_int(budgets["dispatches_in_run"]) or budgets["dispatches_in_run"] < 0
        ):
            raise SchemaError("budgets.dispatches_in_run must be a non-negative integer")
        if "run_started_at" in budgets and budgets["run_started_at"] is not None:
            try:
                parse_utc(budgets["run_started_at"])
            except ValueError as exc:
                raise SchemaError(f"budgets.run_started_at invalid: {exc}") from exc
        if "dispatches_by_layer" in budgets:
            by_layer = budgets["dispatches_by_layer"]
            if not isinstance(by_layer, dict):
                raise SchemaError("budgets.dispatches_by_layer must be an object")
            for k, v in by_layer.items():
                if not isinstance(k, str) or not _is_int(v) or v < 0:
                    raise SchemaError(f"budgets.dispatches_by_layer[{k!r}] must be a non-negative integer")

    if "loop_counters" in data:
        lc = data["loop_counters"]
        if not isinstance(lc, dict):
            raise SchemaError("stack.json loop_counters must be an object")
        if "close_out_reinventory_count" in lc and (
            not _is_int(lc["close_out_reinventory_count"]) or lc["close_out_reinventory_count"] < 0
        ):
            raise SchemaError("loop_counters.close_out_reinventory_count must be >= 0")
        if "story_rerun_done" in lc and not isinstance(lc["story_rerun_done"], bool):
            raise SchemaError("loop_counters.story_rerun_done must be a boolean")

    updated_at = data.get("updated_at")
    if not isinstance(updated_at, str) or not updated_at.strip():
        raise SchemaError("stack.json updated_at must be a non-empty string")


def validate_state(data: dict[str, Any]) -> None:
    """Validate state.json structure and lifecycle invariants."""
    if not isinstance(data, dict):
        raise SchemaError("state.json must be a JSON object")
    if data.get("schema_version") != 1:
        raise SchemaError(f"state.json schema_version must be 1, got {data.get('schema_version')!r}")

    anchor = data.get("git_anchor")
    if not isinstance(anchor, dict):
        raise SchemaError("state.json git_anchor must be an object")
    if not isinstance(anchor.get("repo"), str) or not anchor["repo"].strip():
        raise SchemaError("git_anchor.repo must be a non-empty string")
    validate_branch_name(anchor.get("branch", ""))
    if not isinstance(anchor.get("target_branch"), str) or not anchor["target_branch"].strip():
        raise SchemaError("git_anchor.target_branch must be a non-empty string")
    _validate_sha(anchor.get("base_sha"), "git_anchor.base_sha")
    _validate_sha(anchor.get("branch_tip_sha"), "git_anchor.branch_tip_sha")

    lifecycle = data.get("lifecycle")
    if not isinstance(lifecycle, dict):
        raise SchemaError("state.json lifecycle must be an object")
    phase = lifecycle.get("phase")
    if phase not in STATE_PHASES:
        raise SchemaError(f"Invalid lifecycle.phase: {phase!r}")
    pass_val = lifecycle.get("pass")
    if pass_val not in PASS_VALUES:
        raise SchemaError(f"Invalid lifecycle.pass: {pass_val!r}")
    blocked_from = lifecycle.get("blocked_from")
    if phase == "BLOCKED":
        if blocked_from not in STATE_PHASES:
            raise SchemaError(
                f"lifecycle.blocked_from must be a valid phase when phase is BLOCKED, got {blocked_from!r}"
            )
    else:
        if blocked_from is not None:
            raise SchemaError(
                f"lifecycle.blocked_from must be null outside BLOCKED, got {blocked_from!r}"
            )

    gates = data.get("gates")
    if not isinstance(gates, dict):
        raise SchemaError("state.json gates must be an object")
    for gate_key in ("gate_1_plan_approved", "gate_2_release_approved"):
        if not isinstance(gates.get(gate_key), bool):
            raise SchemaError(f"gates.{gate_key} must be a boolean")

    retries = data.get("retries")
    if not isinstance(retries, dict):
        raise SchemaError("state.json retries must be an object")
    if not _is_int(retries.get("count")) or retries["count"] < 0:
        raise SchemaError("retries.count must be a non-negative integer")
    if not _is_int(retries.get("max_allowed")) or retries["max_allowed"] < 1:
        raise SchemaError("retries.max_allowed must be an integer >= 1")

    artifacts = data.get("artifacts")
    if not isinstance(artifacts, dict):
        raise SchemaError("state.json artifacts must be an object")
    for art_key in ("plan_file", "handover_file", "roadblocks_file"):
        if not isinstance(artifacts.get(art_key), str) or not artifacts[art_key].strip():
            raise SchemaError(f"artifacts.{art_key} must be a non-empty string")
    last_verdict = artifacts.get("last_verdict")
    if last_verdict is not None and not isinstance(last_verdict, str):
        raise SchemaError("artifacts.last_verdict must be a string or null")
    _validate_sha(artifacts.get("approved_sha"), "artifacts.approved_sha", allow_none=True)

    if "loop_counters" in data:
        lc = data["loop_counters"]
        if not isinstance(lc, dict):
            raise SchemaError("state.json loop_counters must be an object")
        if "plan_redispatch_count" in lc and (
            not _is_int(lc["plan_redispatch_count"]) or lc["plan_redispatch_count"] < 0
        ):
            raise SchemaError("loop_counters.plan_redispatch_count must be >= 0")

    updated_at = data.get("updated_at")
    if not isinstance(updated_at, str) or not updated_at.strip():
        raise SchemaError("state.json updated_at must be a non-empty string")


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"State file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SchemaError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise SchemaError(f"Expected JSON object in {path}")
    return raw


def load_stack(state_root: str | Path, name: str) -> dict[str, Any]:
    """Load, migrate, and validate S/stacks/<name>/stack.json."""
    path = stack_dir(state_root, name) / "stack.json"
    data = migrate_stack(_read_json_file(path))
    validate_stack(data)
    return data


def save_stack(
    state_root: str | Path,
    name: str,
    data: dict[str, Any],
    *,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Migrate, validate, timestamp, and atomically write S/stacks/<name>/stack.json."""
    out = migrate_stack(data)
    out["updated_at"] = utc_now(now)
    validate_stack(out)
    path = stack_dir(state_root, name) / "stack.json"
    atomic_write_json(path, out)
    return out


def load_state(state_root: str | Path, branch: str) -> dict[str, Any]:
    """Load, migrate, and validate S/<branch>/state.json."""
    path = branch_dir(state_root, branch) / "state.json"
    data = migrate_state(_read_json_file(path))
    validate_state(data)
    return data


def save_state(
    state_root: str | Path,
    branch: str,
    data: dict[str, Any],
    *,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Migrate, validate, timestamp, and atomically write S/<branch>/state.json."""
    out = migrate_state(data)
    out["updated_at"] = utc_now(now)
    validate_state(out)
    path = branch_dir(state_root, branch) / "state.json"
    atomic_write_json(path, out)
    return out


def transition_state(
    state: dict[str, Any],
    to_phase: str,
    *,
    pass_name: str | None = None,
    branch_tip_sha: str | None = None,
    base_sha: str | None = None,
    approved_sha: Any = _UNSET,
    gate_1: bool | None = None,
    gate_2: bool | None = None,
    reset_retries: bool = False,
    increment_retries: bool = False,
    last_verdict: Any = _UNSET,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Apply a validated lifecycle transition to a state.json dict."""
    out = migrate_state(state)
    validate_state(out)

    if to_phase not in STATE_PHASES:
        raise SchemaError(f"Invalid target phase: {to_phase!r}")

    prior_phase = out["lifecycle"]["phase"]
    if gate_1 is not None:
        out["gates"]["gate_1_plan_approved"] = bool(gate_1)
    if gate_2 is not None:
        out["gates"]["gate_2_release_approved"] = bool(gate_2)

    if to_phase == "RELEASED" and not out["gates"]["gate_2_release_approved"]:
        raise InvariantError("Cannot enter RELEASED while gate_2_release_approved is False")

    if to_phase == "PLANNING":
        out["gates"]["gate_1_plan_approved"] = False
        out["loop_counters"]["plan_redispatch_count"] = 0

    if to_phase == "IMPLEMENTING":
        if not out["gates"]["gate_1_plan_approved"]:
            raise InvariantError("Cannot enter IMPLEMENTING while gate_1_plan_approved is False")
        if approved_sha not in (_UNSET, None):
            raise InvariantError("Entering IMPLEMENTING always clears approved_sha to null")
        out["artifacts"]["approved_sha"] = None
        out["gates"]["gate_2_release_approved"] = False
        if pass_name is not None:
            if pass_name not in PASS_VALUES:
                raise SchemaError(f"Invalid pass value: {pass_name!r}")
            out["lifecycle"]["pass"] = pass_name
        elif prior_phase != "BLOCKED":
            raise InvariantError(
                "Entering IMPLEMENTING requires pass_name unless retrying from BLOCKED"
            )
    else:
        if pass_name is not None:
            if pass_name not in PASS_VALUES:
                raise SchemaError(f"Invalid pass value: {pass_name!r}")
            out["lifecycle"]["pass"] = pass_name

    if to_phase == "BLOCKED":
        if prior_phase != "BLOCKED":
            out["lifecycle"]["blocked_from"] = prior_phase
    else:
        out["lifecycle"]["blocked_from"] = None

    out["lifecycle"]["phase"] = to_phase

    if branch_tip_sha is not None:
        out["git_anchor"]["branch_tip_sha"] = branch_tip_sha
    if base_sha is not None:
        out["git_anchor"]["base_sha"] = base_sha
    if approved_sha is not _UNSET and to_phase != "IMPLEMENTING":
        out["artifacts"]["approved_sha"] = approved_sha
    if last_verdict is not _UNSET:
        out["artifacts"]["last_verdict"] = last_verdict

    if reset_retries:
        out["retries"]["count"] = 0
    if increment_retries:
        out["retries"]["count"] += 1

    out["updated_at"] = utc_now(now)
    validate_state(out)
    return out


def is_provisional_unattended(provisional_dir: str | Path) -> bool:
    """Return True if provisional decisions.md reflects an active unattended opt-in."""
    decisions_path = Path(provisional_dir) / "decisions.md"
    if not decisions_path.exists():
        return False
    unattended = False
    current_touchpoint: str | None = None
    for raw_line in decisions_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            parts = line[3:].split()
            current_touchpoint = parts[1] if len(parts) >= 2 else None
        elif line.startswith("Ruling:"):
            ruling = line[len("Ruling:"):].strip().lower()
            if current_touchpoint == "Start" and ruling.startswith("unattended opt-in"):
                unattended = True
            elif ruling.startswith("downgraded from unattended to attended"):
                unattended = False
    return unattended


def _append_attend_decision(
    decisions_path: Path, touchpoint: str, now: datetime | str | None
) -> None:
    append_decision(
        decisions_path,
        touchpoint=touchpoint,
        branch="-",
        reply="attend",
        ruling="downgraded from unattended to attended mode; subsequent gates require human approval",
        reason="human requested attended mode",
        cost_if_wrong="none; subsequent gates pause for human approval",
        now=now,
    )


def downgrade_to_attended(
    state_root: str | Path,
    *,
    stack_name: str | None = None,
    provisional_path: str | Path | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Downgrade an unattended stack or provisional folder to attended mode (idempotent)."""
    if bool(stack_name) == bool(provisional_path):
        raise ValueError("Provide exactly one of stack_name or provisional_path")

    if stack_name:
        stack = load_stack(state_root, stack_name)
        was_unattended = bool(stack.get("unattended"))
        if was_unattended:
            stack.pop("unattended", None)
            save_stack(state_root, stack_name, stack, now=now)
            _append_attend_decision(
                stack_dir(state_root, stack_name) / "decisions.md", stack["phase"], now
            )
        return {
            "status": "OK",
            "target": "stack",
            "stack_name": stack_name,
            "was_unattended": was_unattended,
            "changed": was_unattended,
            "unattended": False,
        }

    assert provisional_path is not None
    prov_dir = validate_provisional_path(state_root, provisional_path)
    was_unattended = is_provisional_unattended(prov_dir)
    if was_unattended:
        _append_attend_decision(prov_dir / "decisions.md", "Start", now)
    return {
        "status": "OK",
        "target": "provisional",
        "provisional_path": str(prov_dir),
        "was_unattended": was_unattended,
        "changed": was_unattended,
        "unattended": False,
    }
