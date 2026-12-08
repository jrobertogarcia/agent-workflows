#!/usr/bin/env python3
"""Unified control-plane CLI for orchestrate state management."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from archive import archive_stack  # noqa: E402
from boot import drift_check, locate, reconcile  # noqa: E402
from budgets import (  # noqa: E402
    LOOP_COUNTERS,
    check_budgets,
    get_loop_counter,
    increment_loop_counter,
    record_dispatch,
    reset_budgets,
    reset_loop_counter,
)
from lock import (  # noqa: E402
    DEFAULT_TTL_SECONDS,
    LockContentionError,
    acquire_lock,
    lock_status,
    release_lock,
)
from nearmiss import detect_unattended  # noqa: E402
from paths import ControlPlaneError, resolve_state_root, stack_dir  # noqa: E402
from state import (  # noqa: E402
    PASS_VALUES,
    STACK_PHASES,
    STATE_PHASES,
    _UNSET,
    downgrade_to_attended,
    load_stack,
    load_state,
    new_stack,
    new_state,
    save_stack,
    save_state,
    transition_state,
)
from status import format_status_text, get_status  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_HALT = 3
HALT_STATUSES = frozenset({"HALT", "LOCKED", "BUDGET_EXCEEDED"})


def _parse_bool(value: str) -> bool:
    low = value.strip().lower()
    if low in ("true", "1", "yes"):
        return True
    if low in ("false", "0", "no"):
        return False
    raise argparse.ArgumentTypeError(f"Expected true/false, got {value!r}")


def _read_json_input(file_path: str | None, json_data: str | None) -> Any:
    if file_path and json_data:
        raise ValueError("Specify at most one of --file or --json-data")
    if file_path:
        return json.loads(Path(file_path).read_text(encoding="utf-8"))
    if json_data is not None:
        return json.loads(json_data)
    return json.loads(sys.stdin.read())


def _emit(payload: dict[str, Any]) -> int:
    print(json.dumps(payload, indent=2))
    return EXIT_HALT if payload.get("status") in HALT_STATUSES else EXIT_OK


def _root_from_args(args: argparse.Namespace) -> Path:
    return resolve_state_root(worktree=args.worktree, state_root=args.state_root)


def _cmd_stack(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    if args.subcmd == "init":
        layers = json.loads(args.layers_json) if args.layers_json else []
        data = new_stack(
            args.stack,
            args.trunk,
            git_common_dir=args.git_common_dir,
            phase=args.phase,
            unattended=args.unattended,
            layers=layers,
            active_layer_index=args.active_layer_index,
            now=args.now,
        )
        saved = save_stack(root, args.stack, data, now=args.now)
        return _emit({"status": "OK", "stack": saved})
    if args.subcmd == "read":
        return _emit({"status": "OK", "stack": load_stack(root, args.stack)})
    if args.subcmd == "write":
        raw = _read_json_input(args.file, args.json_data)
        saved = save_stack(root, args.stack, raw, now=args.now)
        return _emit({"status": "OK", "stack": saved})
    if args.subcmd == "update":
        stack = load_stack(root, args.stack)
        if args.phase is not None:
            stack["phase"] = args.phase
        if args.clear_blocked:
            stack["blocked"] = None
        elif args.blocked is not None:
            stack["blocked"] = args.blocked
        if args.clear_active_layer_index:
            stack["active_layer_index"] = None
        elif args.active_layer_index is not None:
            stack["active_layer_index"] = args.active_layer_index
        if args.git_common_dir is not None:
            stack["git_common_dir"] = args.git_common_dir
        if args.layers_json is not None:
            stack["layers"] = json.loads(args.layers_json)
        saved = save_stack(root, args.stack, stack, now=args.now)
        return _emit({"status": "OK", "stack": saved})
    raise ValueError(f"Unknown stack subcommand: {args.subcmd}")


def _cmd_state(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    if args.subcmd == "init":
        data = new_state(
            args.repo,
            args.branch,
            args.target,
            args.base_sha,
            args.tip_sha,
            phase=args.phase,
            pass_name=args.pass_name,
            max_retries=args.max_retries,
            now=args.now,
        )
        saved = save_state(root, args.branch, data, now=args.now)
        return _emit({"status": "OK", "state": saved})
    if args.subcmd == "read":
        return _emit({"status": "OK", "state": load_state(root, args.branch)})
    if args.subcmd == "write":
        raw = _read_json_input(args.file, args.json_data)
        saved = save_state(root, args.branch, raw, now=args.now)
        return _emit({"status": "OK", "state": saved})
    if args.subcmd == "migrate":
        loaded = load_state(root, args.branch)
        saved = save_state(root, args.branch, loaded, now=args.now)
        return _emit({"status": "OK", "state": saved})
    if args.subcmd == "transition":
        current = load_state(root, args.branch)
        approved_sha: Any = _UNSET
        if args.clear_approved_sha:
            approved_sha = None
        elif args.approved_sha is not None:
            approved_sha = args.approved_sha
        last_verdict: Any = _UNSET
        if args.clear_last_verdict:
            last_verdict = None
        elif args.last_verdict is not None:
            last_verdict = args.last_verdict
        updated = transition_state(
            current,
            args.to,
            pass_name=args.pass_name,
            branch_tip_sha=args.tip_sha,
            base_sha=args.base_sha,
            approved_sha=approved_sha,
            gate_1=args.gate_1,
            gate_2=args.gate_2,
            reset_retries=args.reset_retries,
            increment_retries=args.increment_retries,
            last_verdict=last_verdict,
            now=args.now,
        )
        saved = save_state(root, args.branch, updated, now=args.now)
        return _emit({"status": "OK", "state": saved})
    raise ValueError(f"Unknown state subcommand: {args.subcmd}")


def _cmd_lock(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    s_dir = stack_dir(root, args.stack)
    if args.subcmd == "acquire":
        return _emit(
            acquire_lock(
                s_dir,
                owner=args.owner,
                pid=args.pid,
                ttl_seconds=args.ttl,
                force=args.force,
                now=args.now,
            )
        )
    if args.subcmd == "release":
        return _emit(
            release_lock(
                s_dir,
                owner=args.owner,
                pid=args.pid,
                force=args.force,
            )
        )
    if args.subcmd == "status":
        info = lock_status(s_dir, ttl_seconds=args.ttl, now=args.now)
        return _emit({"status": "OK", **info})
    raise ValueError(f"Unknown lock subcommand: {args.subcmd}")


def _cmd_budget(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    if args.subcmd == "check":
        stack = load_stack(root, args.stack)
        return _emit(check_budgets(stack, branch=args.branch, now=args.now))
    if args.subcmd == "increment":
        return _emit(record_dispatch(root, args.stack, branch=args.branch, now=args.now))
    if args.subcmd == "reset":
        return _emit(
            reset_budgets(
                root,
                args.stack,
                reset_clock=not args.keep_clock,
                reset_counts=not args.keep_counts,
                now=args.now,
            )
        )
    raise ValueError(f"Unknown budget subcommand: {args.subcmd}")


def _cmd_loop(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    if args.subcmd == "increment":
        return _emit(
            increment_loop_counter(
                root,
                counter=args.counter,
                stack_name=args.stack,
                branch=args.branch,
                cap=args.cap,
                now=args.now,
            )
        )
    if args.subcmd == "get":
        return _emit(
            get_loop_counter(
                root,
                counter=args.counter,
                stack_name=args.stack,
                branch=args.branch,
                cap=args.cap,
            )
        )
    if args.subcmd == "reset":
        return _emit(
            reset_loop_counter(
                root,
                counter=args.counter,
                stack_name=args.stack,
                branch=args.branch,
                now=args.now,
            )
        )
    raise ValueError(f"Unknown loop subcommand: {args.subcmd}")


def _cmd_attend(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    return _emit(
        downgrade_to_attended(
            root,
            stack_name=args.stack,
            provisional_path=args.provisional,
            now=args.now,
        )
    )


def _cmd_near_miss(args: argparse.Namespace) -> int:
    if args.file and args.text is not None:
        raise ValueError("Specify at most one of --file or --text")
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    elif args.text is not None:
        text = args.text
    else:
        text = sys.stdin.read()
    return _emit(detect_unattended(text))


def _cmd_boot(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    if args.subcmd == "locate":
        return _emit(
            locate(
                root,
                message=args.message,
                stack_name=args.stack,
                provisional_path=args.provisional,
                current_branch=args.branch,
                git_common_dir=args.git_common_dir,
                worktree=args.worktree,
                now=args.now,
            )
        )
    if args.subcmd == "reconcile":
        pr_states = json.loads(args.pr_states_json) if args.pr_states_json else None
        return _emit(
            reconcile(
                root,
                args.stack,
                pr_states=pr_states,
                now=args.now,
            )
        )
    if args.subcmd == "drift":
        worktree = args.worktree or str(Path.cwd())
        return _emit(
            drift_check(
                root,
                args.stack,
                worktree=worktree,
                skip_base_check=args.skip_base_check,
                now=args.now,
            )
        )
    raise ValueError(f"Unknown boot subcommand: {args.subcmd}")


def _cmd_archive(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    return _emit(archive_stack(root, args.stack, now=args.now))


def _cmd_status(args: argparse.Namespace) -> int:
    root = _root_from_args(args)
    payload = get_status(
        root,
        stack_name=args.stack,
        current_branch=args.branch,
        now=args.now,
    )
    if args.json:
        return _emit(payload)
    print(format_status_text(payload))
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ctl.py", description="Orchestrate control-plane CLI")
    parser.add_argument("--state-root", help="Explicit state root directory (S)")
    parser.add_argument("--worktree", help="Git worktree path")
    parser.add_argument("--now", help="Override UTC timestamp (ISO-8601)")

    sub = parser.add_subparsers(dest="command", required=True)

    # stack
    p_stack = sub.add_parser("stack", help="Manage stack.json")
    sp_stack = p_stack.add_subparsers(dest="subcmd", required=True)

    p_si = sp_stack.add_parser("init")
    p_si.add_argument("--stack", required=True)
    p_si.add_argument("--trunk", required=True)
    p_si.add_argument("--git-common-dir")
    p_si.add_argument("--phase", default="ANALYSIS", choices=STACK_PHASES)
    p_si.add_argument("--unattended", action="store_true")
    p_si.add_argument("--layers-json")
    p_si.add_argument("--active-layer-index", type=int)

    p_sr = sp_stack.add_parser("read")
    p_sr.add_argument("--stack", required=True)

    p_sw = sp_stack.add_parser("write")
    p_sw.add_argument("--stack", required=True)
    p_sw.add_argument("--file")
    p_sw.add_argument("--json-data")

    p_su = sp_stack.add_parser("update")
    p_su.add_argument("--stack", required=True)
    p_su.add_argument("--phase", choices=STACK_PHASES)
    p_su.add_argument("--blocked")
    p_su.add_argument("--clear-blocked", action="store_true")
    p_su.add_argument("--active-layer-index", type=int)
    p_su.add_argument("--clear-active-layer-index", action="store_true")
    p_su.add_argument("--git-common-dir")
    p_su.add_argument("--layers-json")

    # state
    p_state = sub.add_parser("state", help="Manage state.json")
    sp_state = p_state.add_subparsers(dest="subcmd", required=True)

    p_sti = sp_state.add_parser("init")
    p_sti.add_argument("--branch", required=True)
    p_sti.add_argument("--repo", required=True)
    p_sti.add_argument("--target", required=True)
    p_sti.add_argument("--base-sha", required=True)
    p_sti.add_argument("--tip-sha", required=True)
    p_sti.add_argument("--phase", default="PLANNING", choices=STATE_PHASES)
    p_sti.add_argument("--pass", dest="pass_name", default="plan", choices=PASS_VALUES)
    p_sti.add_argument("--max-retries", type=int, default=3)

    p_str = sp_state.add_parser("read")
    p_str.add_argument("--branch", required=True)

    p_stw = sp_state.add_parser("write")
    p_stw.add_argument("--branch", required=True)
    p_stw.add_argument("--file")
    p_stw.add_argument("--json-data")

    p_stm = sp_state.add_parser("migrate")
    p_stm.add_argument("--branch", required=True)

    p_stt = sp_state.add_parser("transition")
    p_stt.add_argument("--branch", required=True)
    p_stt.add_argument("--to", required=True, choices=STATE_PHASES)
    p_stt.add_argument("--pass", dest="pass_name", choices=PASS_VALUES)
    p_stt.add_argument("--tip-sha")
    p_stt.add_argument("--base-sha")
    p_stt.add_argument("--approved-sha")
    p_stt.add_argument("--clear-approved-sha", action="store_true")
    p_stt.add_argument("--gate-1", type=_parse_bool)
    p_stt.add_argument("--gate-2", type=_parse_bool)
    p_stt.add_argument("--reset-retries", action="store_true")
    p_stt.add_argument("--increment-retries", action="store_true")
    p_stt.add_argument("--last-verdict")
    p_stt.add_argument("--clear-last-verdict", action="store_true")

    # lock
    p_lock = sub.add_parser("lock", help="Manage stack lockfile")
    sp_lock = p_lock.add_subparsers(dest="subcmd", required=True)

    p_la = sp_lock.add_parser("acquire")
    p_la.add_argument("--stack", required=True)
    p_la.add_argument("--owner")
    p_la.add_argument("--pid", type=int)
    p_la.add_argument("--ttl", type=int, default=DEFAULT_TTL_SECONDS)
    p_la.add_argument("--force", action="store_true")

    p_lr = sp_lock.add_parser("release")
    p_lr.add_argument("--stack", required=True)
    p_lr.add_argument("--owner")
    p_lr.add_argument("--pid", type=int)
    p_lr.add_argument("--force", action="store_true")

    p_ls = sp_lock.add_parser("status")
    p_ls.add_argument("--stack", required=True)
    p_ls.add_argument("--ttl", type=int, default=DEFAULT_TTL_SECONDS)

    # budget
    p_budget = sub.add_parser("budget", help="Manage persisted dispatch and wall-clock budgets")
    sp_budget = p_budget.add_subparsers(dest="subcmd", required=True)

    p_bc = sp_budget.add_parser("check")
    p_bc.add_argument("--stack", required=True)
    p_bc.add_argument("--branch")

    p_bi = sp_budget.add_parser("increment")
    p_bi.add_argument("--stack", required=True)
    p_bi.add_argument("--branch")

    p_br = sp_budget.add_parser("reset")
    p_br.add_argument("--stack", required=True)
    p_br.add_argument("--keep-clock", action="store_true")
    p_br.add_argument("--keep-counts", action="store_true")

    # loop
    p_loop = sub.add_parser("loop", help="Manage persisted loop counters")
    sp_loop = p_loop.add_subparsers(dest="subcmd", required=True)

    for action in ("increment", "get", "reset"):
        p_lp = sp_loop.add_parser(action)
        p_lp.add_argument("--counter", required=True, choices=LOOP_COUNTERS)
        p_lp.add_argument("--stack")
        p_lp.add_argument("--branch")
        if action in ("increment", "get"):
            p_lp.add_argument("--cap", type=int, default=1)

    # attend
    p_attend = sub.add_parser("attend", help="Downgrade unattended stack or provisional run")
    grp_attend = p_attend.add_mutually_exclusive_group(required=True)
    grp_attend.add_argument("--stack")
    grp_attend.add_argument("--provisional")

    # near-miss
    p_nm = sub.add_parser("near-miss", help="Detect unattended opt-in or near-miss")
    p_nm.add_argument("--text")
    p_nm.add_argument("--file")

    # boot
    p_boot = sub.add_parser("boot", help="Boot locate, reconcile, and drift checks")
    sp_boot = p_boot.add_subparsers(dest="subcmd", required=True)

    p_bl = sp_boot.add_parser("locate")
    p_bl.add_argument("--message")
    p_bl.add_argument("--stack")
    p_bl.add_argument("--provisional")
    p_bl.add_argument("--branch")
    p_bl.add_argument("--git-common-dir")

    p_brc = sp_boot.add_parser("reconcile")
    p_brc.add_argument("--stack", required=True)
    p_brc.add_argument("--pr-states-json")

    p_bd = sp_boot.add_parser("drift")
    p_bd.add_argument("--stack", required=True)
    p_bd.add_argument("--skip-base-check", action="store_true")

    # archive
    p_arch = sub.add_parser("archive", help="Archive stack and branch state into S/archive/")
    p_arch.add_argument("--stack", required=True)

    # status
    p_status = sub.add_parser("status", help="Read-only status report")
    p_status.add_argument("--stack")
    p_status.add_argument("--branch")
    p_status.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "stack": _cmd_stack,
        "state": _cmd_state,
        "lock": _cmd_lock,
        "budget": _cmd_budget,
        "loop": _cmd_loop,
        "attend": _cmd_attend,
        "near-miss": _cmd_near_miss,
        "boot": _cmd_boot,
        "archive": _cmd_archive,
        "status": _cmd_status,
    }
    try:
        return handlers[args.command](args)
    except LockContentionError as exc:
        print(json.dumps({"status": "LOCKED", "error": str(exc), "holder": exc.holder}, indent=2))
        return EXIT_HALT
    except (ControlPlaneError, ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(
            json.dumps(
                {
                    "status": "ERROR",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
                indent=2,
            )
        )
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
