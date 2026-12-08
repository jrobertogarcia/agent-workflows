"""Atomic stack-level lockfile with cross-platform PID liveness and TTL stale recovery."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from paths import ControlPlaneError, parse_utc, utc_now

DEFAULT_TTL_SECONDS = 21600
IN_FLIGHT_GRACE_SECONDS = 2.0
IN_FLIGHT_RETRY_SLEEP = 0.05
IN_FLIGHT_RETRIES = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


class LockContentionError(ControlPlaneError):
    """Raised when a stack lock is held by another active caller."""

    def __init__(self, message: str, *, holder: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.holder = holder


def is_pid_alive(pid: int) -> bool:
    """Return True if a positive integer PID appears alive on the current host."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_uint32()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _lock_path(stack_path: str | Path) -> Path:
    return Path(stack_path) / ".lock"


def _inspect_lock_file(
    path: Path,
    *,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: datetime | str | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Inspect an existing lockfile. Returns (is_stale, stale_reason, holder)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True, "corrupt", None
    if not isinstance(raw, dict):
        return True, "corrupt", None

    acquired_raw = raw.get("acquired_at")
    try:
        acquired_dt = parse_utc(acquired_raw)
    except (ValueError, TypeError):
        return True, "corrupt", raw

    now_dt = parse_utc(utc_now(now))
    age_seconds = (now_dt - acquired_dt).total_seconds()
    if age_seconds > ttl_seconds:
        return True, "expired", raw

    pid = raw.get("pid")
    if (
        raw.get("hostname") == socket.gethostname()
        and isinstance(pid, int)
        and not isinstance(pid, bool)
        and pid > 0
        and not is_pid_alive(pid)
    ):
        return True, "dead_pid", raw

    return False, None, raw


def _inspect_for_acquire(
    path: Path,
    *,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: datetime | str | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Inspect an existing lockfile during acquire, guarding against 0-byte write races."""
    stale, reason, existing = _inspect_lock_file(path, ttl_seconds=ttl_seconds, now=now)
    if reason != "corrupt":
        return stale, reason, existing

    for _ in range(IN_FLIGHT_RETRIES):
        try:
            st = path.stat()
        except FileNotFoundError:
            return False, "vanished", None
        if (time.time() - st.st_mtime) >= IN_FLIGHT_GRACE_SECONDS:
            return True, "corrupt", None
        time.sleep(IN_FLIGHT_RETRY_SLEEP)
        if not path.exists():
            return False, "vanished", None
        stale, reason, existing = _inspect_lock_file(path, ttl_seconds=ttl_seconds, now=now)
        if reason != "corrupt":
            return stale, reason, existing

    try:
        st = path.stat()
    except FileNotFoundError:
        return False, "vanished", None
    if st.st_size == 0 and (time.time() - st.st_mtime) < IN_FLIGHT_GRACE_SECONDS:
        return False, None, None
    return True, "corrupt", None


def acquire_lock(
    stack_path: str | Path,
    *,
    owner: str | None = None,
    pid: int | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    force: bool = False,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Atomically acquire S/stacks/<name>/.lock, reclaiming stale locks when safe."""
    if pid is not None and (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0):
        raise ValueError("pid must be a positive integer or None")
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds < 1:
        raise ValueError("ttl_seconds must be a positive integer")

    target_dir = Path(stack_path)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = _lock_path(target_dir)

    holder: dict[str, Any] = {
        "pid": pid,
        "hostname": socket.gethostname(),
        "acquired_at": utc_now(now),
        "owner": owner,
    }
    payload_bytes = (json.dumps(holder, indent=2) + "\n").encode("utf-8")

    reclaimed = False
    last_holder: dict[str, Any] | None = None

    for _ in range(5):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not path.exists():
                continue
            if force:
                _, _, existing = _inspect_lock_file(
                    path, ttl_seconds=ttl_seconds, now=now
                )
                last_holder = existing
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                reclaimed = True
                continue
            stale, reason, existing = _inspect_for_acquire(
                path, ttl_seconds=ttl_seconds, now=now
            )
            if reason == "vanished":
                continue
            last_holder = existing
            if stale:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                reclaimed = True
                continue
            raise LockContentionError(
                f"Stack lock already held at {path}", holder=existing
            )
        try:
            os.write(fd, payload_bytes)
            os.fsync(fd)
        except Exception:
            os.close(fd)
            try:
                path.unlink()
            except OSError:
                pass
            raise
        os.close(fd)
        return {
            "status": "OK",
            "lock_path": str(path),
            "holder": holder,
            "reclaimed_stale": reclaimed,
        }

    raise LockContentionError(
        f"Failed to acquire lock at {path} after contention retries",
        holder=last_holder,
    )


def release_lock(
    stack_path: str | Path,
    *,
    owner: str | None = None,
    pid: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Release S/stacks/<name>/.lock after verifying holder ownership unless force=True."""
    path = _lock_path(stack_path)
    if not path.exists():
        return {"status": "OK", "released": False, "reason": "not_locked", "lock_path": str(path)}

    if not force:
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = None
        if isinstance(existing, dict):
            lock_owner = existing.get("owner")
            lock_pid = existing.get("pid")
            if lock_owner is not None:
                if owner != lock_owner:
                    raise LockContentionError(
                        f"Cannot release lock owned by {lock_owner!r} (caller owner: {owner!r})",
                        holder=existing,
                    )
            elif lock_pid is not None:
                if pid != lock_pid:
                    raise LockContentionError(
                        f"Cannot release lock owned by pid {lock_pid!r} (caller pid: {pid!r})",
                        holder=existing,
                    )

    try:
        path.unlink()
    except FileNotFoundError:
        return {"status": "OK", "released": False, "reason": "not_locked", "lock_path": str(path)}
    return {"status": "OK", "released": True, "lock_path": str(path)}


def lock_status(
    stack_path: str | Path,
    *,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Read-only inspection of S/stacks/<name>/.lock."""
    path = _lock_path(stack_path)
    if not path.exists():
        return {
            "locked": False,
            "stale": False,
            "stale_reason": None,
            "holder": None,
        }
    stale, reason, holder = _inspect_lock_file(path, ttl_seconds=ttl_seconds, now=now)
    return {
        "locked": True,
        "stale": stale,
        "stale_reason": reason,
        "holder": holder,
    }
