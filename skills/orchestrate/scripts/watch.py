"""Find finished runs whose close-out has not been prepared yet."""

from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from boot import _scan_stacks
from git_pr import GhRunner, _proc_error
from paths import ControlPlaneError, atomic_write_json, parse_utc, stacks_root, utc_now

WATCH_FILE = "close-out-watch.json"
GH_TIMEOUT_SECONDS = 30
SCAN_THREADS = 8


def _gh_with_timeout(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        timeout=GH_TIMEOUT_SECONDS,
    )


def enable(home: str | Path, *, now: datetime | str | None = None) -> dict[str, Any]:
    """Start watching from now; runs that finished earlier are ignored."""
    enabled_at = utc_now(now)
    atomic_write_json(Path(home).expanduser() / WATCH_FILE, {"enabled_at": enabled_at})
    return {"status": "OK", "enabled_at": enabled_at}


def _read_enabled_at(home: Path) -> datetime:
    path = home / WATCH_FILE
    try:
        return parse_utc(json.loads(path.read_text(encoding="utf-8"))["enabled_at"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ControlPlaneError(
            f"Close-out watch is not on: {path} is missing or invalid. Run `watch enable` first."
        ) from exc


def _is_candidate(stack: dict[str, Any]) -> bool:
    layers = stack["layers"]
    return (
        not stack.get("blocked")
        and stack["phase"] in ("LAYERS", "CLOSE_OUT")
        and bool(layers)
        and all(layer["status"] == "RELEASED" and layer.get("pr") for layer in layers)
    )


def _view_pr(pr: int, checkout: Path, gh: GhRunner) -> dict[str, Any]:
    res = gh(["pr", "view", str(pr), "--json", "state,url,closedAt"], checkout)
    if res.returncode != 0:
        raise ControlPlaneError(_proc_error(res, "gh pr view failed"))
    data = json.loads(res.stdout)
    if not isinstance(data, dict) or data.get("state") not in ("OPEN", "MERGED", "CLOSED"):
        raise ControlPlaneError("unexpected gh pr view output")
    return data


def _check_stack(
    state_root: Path, name: str, stack: dict[str, Any], enabled_at: datetime, gh: GhRunner
) -> tuple[datetime, dict[str, Any]] | None:
    """Return (latest close, ready entry), or None when the run is not newly finished."""
    common_dir = stack.get("git_common_dir")
    if not common_dir:
        raise ControlPlaneError("no checkout recorded")
    checkout = Path(common_dir).parent
    if not checkout.is_dir():
        raise ControlPlaneError(f"checkout not found: {checkout}")

    pr_states: dict[str, dict[str, Any]] = {}
    closed_at: list[datetime] = []
    for layer in stack["layers"]:
        pr = layer["pr"]
        try:
            data = _view_pr(pr, checkout, gh)
            if data["state"] == "OPEN":
                return None
            closed_at.append(parse_utc(data.get("closedAt")))
        except (ControlPlaneError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise ControlPlaneError(f"PR #{pr}: {exc}") from exc
        pr_states[str(pr)] = {"state": data["state"], "url": data.get("url")}

    latest = max(closed_at)
    if latest <= enabled_at:
        return None
    return latest, {
        "repo": state_root.name,
        "stack_name": name,
        "state_root": str(state_root),
        "worktree": str(checkout),
        "pr_states": pr_states,
    }


def scan(home: str | Path, *, gh_runner: GhRunner | None = None) -> dict[str, Any]:
    """List runs whose pull requests all closed after the watch was enabled. Changes no file."""
    home = Path(home).expanduser().resolve()
    enabled_at = _read_enabled_at(home)
    gh = gh_runner or _gh_with_timeout
    candidates = [
        (state_root, name, stack)
        for state_root in sorted(home.iterdir())
        if stacks_root(state_root).is_dir()
        for name, stack in _scan_stacks(state_root).items()
        if _is_candidate(stack)
    ]

    finished: list[tuple[datetime, dict[str, Any]]] = []
    unavailable: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=SCAN_THREADS) as pool:
        checks = [pool.submit(_check_stack, *candidate, enabled_at, gh) for candidate in candidates]
        for (state_root, name, _), check in zip(candidates, checks):
            try:
                result = check.result()
            except ControlPlaneError as exc:
                unavailable.append({"repo": state_root.name, "stack_name": name, "reason": str(exc)})
                continue
            if result is not None:
                finished.append(result)

    finished.sort(key=lambda item: item[0])
    return {
        "status": "OK",
        "enabled_at": utc_now(enabled_at),
        "ready": [entry for _, entry in finished],
        "unavailable": unavailable,
    }
