"""Comprehensive unit and integration tests for orchestrate control-plane CLI (Layer 3)."""

from __future__ import annotations

import contextlib
import ctypes
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "orchestrate" / "scripts"
CTL_PATH = SCRIPTS_DIR / "ctl.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import archive as archive_mod  # noqa: E402
import boot as boot_mod  # noqa: E402
import budgets as budgets_mod  # noqa: E402
import ctl as ctl_mod  # noqa: E402
import lock as lock_mod  # noqa: E402
import nearmiss as nearmiss_mod  # noqa: E402
import paths as paths_mod  # noqa: E402
import state as state_mod  # noqa: E402
import status as status_mod  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_temp_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test User")
    (repo_dir / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo_dir, "add", "README.md")
    _git(repo_dir, "commit", "-m", "init")
    return _git(repo_dir, "rev-parse", "HEAD")


class AtomicIOAndPathSafetyTests(unittest.TestCase):
    def test_atomic_write_replaces_file_with_no_temp_leftovers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "state.json"
            paths_mod.atomic_write_json(target, {"v": 1})
            paths_mod.atomic_write_json(target, {"v": 2})
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"v": 2})
            self.assertEqual([p.name for p in Path(td).iterdir()], ["state.json"])

    def test_atomic_write_failure_preserves_original_and_cleans_temp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "state.json"
            paths_mod.atomic_write_json(target, {"v": 1})
            with mock.patch("paths.os.replace", side_effect=OSError("simulated crash")):
                with self.assertRaises(OSError):
                    paths_mod.atomic_write_json(target, {"v": 2})
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"v": 1})
            self.assertEqual([p.name for p in Path(td).iterdir()], ["state.json"])

    def test_invalid_stack_names_rejected(self) -> None:
        bad_names = [
            "",
            "stacks",
            "archive",
            ".start.abc",
            "../bad",
            "Upper",
            "-leading",
            "a" * 41,
            "has_underscore",
        ]
        for bad in bad_names:
            with self.subTest(name=bad):
                with self.assertRaises(paths_mod.PathValidationError):
                    paths_mod.validate_stack_name(bad)
        self.assertEqual(paths_mod.validate_stack_name("valid-stack-01"), "valid-stack-01")

    def test_invalid_branch_names_rejected(self) -> None:
        bad_branches = [
            "",
            "stacks",
            "archive",
            "stacks/foo",
            "archive/bar",
            "../escape",
            "feat/../escape",
            "/abs/path",
            "trailing/",
            "double//slash",
            "null\x00byte",
        ]
        for bad in bad_branches:
            with self.subTest(branch=bad):
                with self.assertRaises(paths_mod.PathValidationError):
                    paths_mod.validate_branch_name(bad)
        self.assertEqual(paths_mod.validate_branch_name("feat/sub/branch"), "feat/sub/branch")

    def test_provisional_path_rejects_symlink_escape_and_existing_stack_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            stacks = root / "stacks"
            stacks.mkdir(parents=True)
            outside = Path(td) / "outside"
            outside.mkdir()

            valid_prov = stacks / ".start.123"
            valid_prov.mkdir()
            self.assertEqual(
                paths_mod.validate_provisional_path(root, ".start.123"),
                valid_prov.resolve(),
            )

            symlink_prov = stacks / ".start.escape"
            symlink_prov.symlink_to(outside)
            with self.assertRaises(paths_mod.PathValidationError):
                paths_mod.validate_provisional_path(root, ".start.escape")

            (valid_prov / "stack.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(paths_mod.PathValidationError):
                paths_mod.validate_provisional_path(root, ".start.123")

    def test_resolve_state_root_from_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "my-demo-repo"
            _init_temp_git_repo(repo)
            resolved = paths_mod.resolve_state_root(worktree=repo)
            self.assertEqual(resolved.name, "my-demo-repo")
            explicit = paths_mod.resolve_state_root(state_root=Path(td) / "custom")
            self.assertEqual(explicit, (Path(td) / "custom").resolve())


class SchemaMigrationAndTransitionsTests(unittest.TestCase):
    def test_migrate_legacy_state_keys_and_pending_step_mapping(self) -> None:
        cases = [
            ("A1", "plan"),
            ("A1-fix", "fix"),
            ("A1f", "short"),
            ("A2f", "short"),
            ("A2", "verify"),
            ("A5", "verify"),
            (None, "verify"),
        ]
        for pending_step, expected_pass in cases:
            with self.subTest(pending_step=pending_step):
                legacy = {
                    "schema_version": 1,
                    "git_anchor": {
                        "repo": "r",
                        "branch": "feat/a",
                        "target_branch": "main",
                        "base_sha": SHA_A,
                        "branch_tip_sha": SHA_A,
                    },
                    "lifecycle": {"phase": "IMPLEMENTING", "blocked_from": None},
                    "gates": {"gate_1_plan_approved": True, "gate_2_release_approved": False},
                    "retries": {"count": 0, "max_allowed": 3},
                    "artifacts": {
                        "plan_file": "plan.md",
                        "handover_file": "handover.md",
                        "roadblocks_file": "roadblocks.md",
                        "last_verdict": None,
                        "approved_sha": None,
                    },
                    "gaps_fix_used": True,
                    "precut_sha": SHA_B,
                    "pending_step": pending_step,
                    "active_skill": "plan-implementation",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
                migrated = state_mod.migrate_state(legacy)
                state_mod.validate_state(migrated)
                self.assertEqual(migrated["lifecycle"]["pass"], expected_pass)
                self.assertEqual(migrated["loop_counters"], {"plan_redispatch_count": 0})
                for old_key in state_mod.LEGACY_STATE_KEYS:
                    self.assertNotIn(old_key, migrated)

    def test_migrate_validate_pass_and_analysis_phase_idempotent_and_disk_roundtrip(self) -> None:
        legacy_state = state_mod.new_state("r", "feat/a", "main", SHA_A, SHA_A, phase="IMPLEMENTING")
        legacy_state["lifecycle"]["pass"] = "validate"
        with self.assertRaises(state_mod.SchemaError):
            state_mod.validate_state(legacy_state)

        migrated_state = state_mod.migrate_state(legacy_state)
        self.assertEqual(migrated_state["schema_version"], 1)
        self.assertEqual(migrated_state["lifecycle"]["pass"], "verify")
        state_mod.validate_state(migrated_state)
        self.assertEqual(state_mod.migrate_state(migrated_state), migrated_state)

        legacy_stack = {
            "schema_version": 1,
            "stack_name": "demo",
            "trunk": "main",
            "phase": "ANALYSIS",
            "blocked": None,
            "active_layer_index": None,
            "layers": [],
            "updated_at": "2026-01-01T00:00:00Z",
        }
        with self.assertRaises(state_mod.SchemaError):
            state_mod.validate_stack(legacy_stack)

        migrated_stack = state_mod.migrate_stack(legacy_stack)
        self.assertEqual(migrated_stack["schema_version"], 1)
        self.assertEqual(migrated_stack["phase"], "STACK_DECOMPOSITION")
        self.assertEqual(migrated_stack["budgets"]["max_dispatches_per_layer"], 12)
        self.assertEqual(migrated_stack["budgets"]["max_dispatches_per_run"], 30)
        self.assertEqual(migrated_stack["budgets"]["max_wall_clock_minutes"], 90)
        state_mod.validate_stack(migrated_stack)
        self.assertEqual(state_mod.migrate_stack(migrated_stack), migrated_stack)

        # Unsupported schema_version still raises SchemaError
        with self.assertRaises(state_mod.SchemaError):
            state_mod.migrate_state({**legacy_state, "schema_version": 2})
        with self.assertRaises(state_mod.SchemaError):
            state_mod.migrate_stack({**legacy_stack, "schema_version": 2})

        # Disk round-trip via load_*/save_*
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stack_path = paths_mod.stack_dir(root, "demo") / "stack.json"
            paths_mod.atomic_write_json(stack_path, legacy_stack)
            loaded_stack = state_mod.load_stack(root, "demo")
            self.assertEqual(loaded_stack["phase"], "STACK_DECOMPOSITION")
            state_mod.save_stack(root, "demo", legacy_stack, now="2026-01-02T00:00:00Z")
            persisted_stack = json.loads(stack_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted_stack["phase"], "STACK_DECOMPOSITION")
            self.assertEqual(persisted_stack["budgets"]["max_dispatches_per_layer"], 12)

            state_path = paths_mod.branch_dir(root, "feat/a") / "state.json"
            paths_mod.atomic_write_json(state_path, legacy_state)
            loaded_state = state_mod.load_state(root, "feat/a")
            self.assertEqual(loaded_state["lifecycle"]["pass"], "verify")
            state_mod.save_state(root, "feat/a", legacy_state, now="2026-01-02T00:00:00Z")
            persisted_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted_state["lifecycle"]["pass"], "verify")

    def test_schema_validation_rejects_invalid_fields(self) -> None:
        st = state_mod.new_state("r", "feat/a", "main", SHA_A, SHA_A)
        bad_sha = dict(st)
        bad_sha["git_anchor"] = {**st["git_anchor"], "base_sha": "short"}
        with self.assertRaises(state_mod.SchemaError):
            state_mod.validate_state(bad_sha)

        bad_blocked = state_mod.new_state("r", "feat/a", "main", SHA_A, SHA_A)
        bad_blocked["lifecycle"]["blocked_from"] = "PLANNING"
        with self.assertRaises(state_mod.SchemaError):
            state_mod.validate_state(bad_blocked)

        bad_blocked_null = state_mod.new_state("r", "feat/a", "main", SHA_A, SHA_A)
        bad_blocked_null["lifecycle"]["phase"] = "BLOCKED"
        bad_blocked_null["lifecycle"]["blocked_from"] = None
        with self.assertRaises(state_mod.SchemaError):
            state_mod.validate_state(bad_blocked_null)

        stk = state_mod.new_stack(
            "demo",
            "main",
            layers=[{"index": 0, "branch": "feat/a", "scope": "s", "pr": None, "status": "PENDING"}],
        )
        stk["active_layer_index"] = 5
        with self.assertRaises(state_mod.SchemaError):
            state_mod.validate_stack(stk)

    def test_transition_invariants(self) -> None:
        st = state_mod.new_state("r", "feat/a", "main", SHA_A, SHA_A)
        with self.assertRaises(state_mod.InvariantError):
            state_mod.transition_state(st, "IMPLEMENTING", pass_name="plan")

        st = state_mod.transition_state(st, "WAITING_PLAN_APPROVAL")
        st = state_mod.transition_state(st, "IMPLEMENTING", pass_name="plan", gate_1=True)
        self.assertTrue(st["gates"]["gate_1_plan_approved"])
        self.assertIsNone(st["artifacts"]["approved_sha"])
        self.assertFalse(st["gates"]["gate_2_release_approved"])

        st = state_mod.transition_state(st, "AUDITING", branch_tip_sha=SHA_B)
        st = state_mod.transition_state(
            st, "WAITING_RELEASE_APPROVAL", approved_sha=SHA_B, last_verdict="APPROVE", gate_2=True
        )
        self.assertEqual(st["artifacts"]["approved_sha"], SHA_B)
        self.assertTrue(st["gates"]["gate_2_release_approved"])

        # Entering IMPLEMENTING clears approved_sha and gate_2
        st = state_mod.transition_state(st, "IMPLEMENTING", pass_name="fix", increment_retries=True)
        self.assertIsNone(st["artifacts"]["approved_sha"])
        self.assertFalse(st["gates"]["gate_2_release_approved"])
        self.assertEqual(st["retries"]["count"], 1)

        # Entering BLOCKED records prior phase; re-entering BLOCKED preserves it
        st = state_mod.transition_state(st, "BLOCKED")
        self.assertEqual(st["lifecycle"]["blocked_from"], "IMPLEMENTING")
        st = state_mod.transition_state(st, "BLOCKED")
        self.assertEqual(st["lifecycle"]["blocked_from"], "IMPLEMENTING")

        # Retrying from BLOCKED preserves pass without requiring pass_name
        st = state_mod.transition_state(st, "IMPLEMENTING")
        self.assertIsNone(st["lifecycle"]["blocked_from"])
        self.assertEqual(st["lifecycle"]["pass"], "fix")

        # Entering RELEASED requires gate_2_release_approved == True
        with self.assertRaises(state_mod.InvariantError):
            state_mod.transition_state(st, "RELEASED")
        released = state_mod.transition_state(st, "RELEASED", gate_2=True)
        self.assertEqual(released["lifecycle"]["phase"], "RELEASED")
        self.assertTrue(released["gates"]["gate_2_release_approved"])

        # Entering PLANNING clears gate_1 and resets plan_redispatch_count
        st["loop_counters"]["plan_redispatch_count"] = 2
        st = state_mod.transition_state(st, "PLANNING", reset_retries=True)
        self.assertFalse(st["gates"]["gate_1_plan_approved"])
        self.assertEqual(st["loop_counters"]["plan_redispatch_count"], 0)
        self.assertEqual(st["retries"]["count"], 0)


class LockfileTests(unittest.TestCase):
    def test_acquire_with_pid_none_blocks_concurrent_caller_within_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            s_dir = Path(td) / "demo"
            res = lock_mod.acquire_lock(s_dir, owner="session-1", pid=None, now="2026-01-01T00:00:00Z")
            self.assertFalse(res["reclaimed_stale"])
            self.assertIsNone(res["holder"]["pid"])
            with self.assertRaises(lock_mod.LockContentionError) as ctx:
                lock_mod.acquire_lock(s_dir, owner="session-2", pid=None, now="2026-01-01T01:00:00Z")
            self.assertEqual(ctx.exception.holder["owner"], "session-1")

    def test_live_pid_blocks_and_dead_pid_reclaims(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            s_dir = Path(td) / "demo"
            live_pid = os.getpid()
            lock_mod.acquire_lock(s_dir, owner="s1", pid=live_pid, now="2026-01-01T00:00:00Z")
            with self.assertRaises(lock_mod.LockContentionError):
                lock_mod.acquire_lock(s_dir, owner="s2", pid=live_pid, now="2026-01-01T00:05:00Z")

            with mock.patch("lock.is_pid_alive", return_value=False):
                reclaimed = lock_mod.acquire_lock(
                    s_dir, owner="s2", pid=None, now="2026-01-01T00:06:00Z"
                )
            self.assertTrue(reclaimed["reclaimed_stale"])
            self.assertEqual(reclaimed["holder"]["owner"], "s2")

    def test_ttl_expiry_corrupt_and_remote_host_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            s_dir = Path(td) / "demo"
            lock_mod.acquire_lock(s_dir, owner="s1", ttl_seconds=60, now="2026-01-01T00:00:00Z")
            reclaimed = lock_mod.acquire_lock(
                s_dir, owner="s2", ttl_seconds=60, now="2026-01-01T00:02:00Z"
            )
            self.assertTrue(reclaimed["reclaimed_stale"])

            # Corrupt lock is reclaimed
            (s_dir / ".lock").write_text("{broken json", encoding="utf-8")
            reclaimed2 = lock_mod.acquire_lock(s_dir, owner="s3", now="2026-01-01T00:03:00Z")
            self.assertTrue(reclaimed2["reclaimed_stale"])

            # Different hostname within TTL is rejected unless force=True
            (s_dir / ".lock").write_text(
                json.dumps(
                    {
                        "pid": 999999,
                        "hostname": "other-host.local",
                        "acquired_at": "2026-01-01T00:03:00Z",
                        "owner": "remote",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(lock_mod.LockContentionError):
                lock_mod.acquire_lock(s_dir, owner="local", now="2026-01-01T00:04:00Z")
            forced = lock_mod.acquire_lock(
                s_dir, owner="local", force=True, now="2026-01-01T00:04:00Z"
            )
            self.assertTrue(forced["reclaimed_stale"])

    def test_release_owner_verification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            s_dir = Path(td) / "demo"
            lock_mod.acquire_lock(s_dir, owner="alice")
            with self.assertRaises(lock_mod.LockContentionError):
                lock_mod.release_lock(s_dir, owner="bob")
            res = lock_mod.release_lock(s_dir, owner="alice")
            self.assertTrue(res["released"])
            self.assertFalse(lock_mod.lock_status(s_dir)["locked"])

            lock_mod.acquire_lock(s_dir, owner="alice")
            res_force = lock_mod.release_lock(s_dir, owner="bob", force=True)
            self.assertTrue(res_force["released"])

    def test_is_pid_alive_posix_and_mocked_windows(self) -> None:
        with mock.patch("lock.sys.platform", "linux"):
            with mock.patch("lock.os.kill", return_value=None):
                self.assertTrue(lock_mod.is_pid_alive(1234))
            with mock.patch("lock.os.kill", side_effect=PermissionError):
                self.assertTrue(lock_mod.is_pid_alive(1234))
            with mock.patch("lock.os.kill", side_effect=ProcessLookupError):
                self.assertFalse(lock_mod.is_pid_alive(1234))
            self.assertFalse(lock_mod.is_pid_alive(0))
            self.assertFalse(lock_mod.is_pid_alive(-1))

        # Mocked Windows ctypes.windll.kernel32
        def _run_win_case(handle_val: int, get_exit_ok: int, exit_code_val: int) -> tuple[bool, int]:
            closed: list[int] = []

            def fake_open(_access: int, _inherit: bool, _pid: int) -> int:
                return handle_val

            def fake_get_exit(_handle: int, out_ptr: object) -> int:
                out_ptr._obj.value = exit_code_val  # type: ignore[attr-defined]
                return get_exit_ok

            def fake_close(handle: int) -> int:
                closed.append(handle)
                return 1

            fake_kernel32 = SimpleNamespace(
                OpenProcess=fake_open,
                GetExitCodeProcess=fake_get_exit,
                CloseHandle=fake_close,
            )
            fake_windll = SimpleNamespace(kernel32=fake_kernel32)
            with (
                mock.patch("lock.sys.platform", "win32"),
                mock.patch.object(lock_mod.ctypes, "windll", fake_windll, create=True),
            ):
                alive = lock_mod.is_pid_alive(4321)
            self.assertEqual(fake_open.argtypes, [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32])
            self.assertIs(fake_open.restype, ctypes.c_void_p)
            self.assertEqual(
                fake_get_exit.argtypes, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            )
            self.assertIs(fake_get_exit.restype, ctypes.c_int)
            self.assertEqual(fake_close.argtypes, [ctypes.c_void_p])
            self.assertIs(fake_close.restype, ctypes.c_int)
            return alive, len(closed)

        self.assertEqual(_run_win_case(100, 1, lock_mod.STILL_ACTIVE), (True, 1))
        self.assertEqual(_run_win_case(100, 1, 0), (False, 1))
        self.assertEqual(_run_win_case(0, 1, lock_mod.STILL_ACTIVE), (False, 0))

    def test_zero_byte_in_flight_lock_race_and_stale_reclaim(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            s_dir = Path(td) / "demo"
            s_dir.mkdir()
            lock_path = s_dir / ".lock"

            # 1) Fresh 0-byte lock that gets populated during grace retry -> LockContentionError with holder
            lock_path.write_text("", encoding="utf-8")
            holder_payload = json.dumps(
                {
                    "pid": None,
                    "hostname": "host-a",
                    "acquired_at": "2026-01-01T00:00:00Z",
                    "owner": "in-flight-owner",
                }
            )

            def _populate_on_sleep(_secs: float) -> None:
                lock_path.write_text(holder_payload, encoding="utf-8")

            with mock.patch("lock.time.sleep", side_effect=_populate_on_sleep):
                with self.assertRaises(lock_mod.LockContentionError) as ctx:
                    lock_mod.acquire_lock(s_dir, owner="contender", now="2026-01-01T00:00:01Z")
            self.assertEqual(ctx.exception.holder["owner"], "in-flight-owner")
            self.assertTrue(lock_path.exists())

            # 2) Fresh 0-byte lock that stays empty within grace window -> LockContentionError, not unlinked
            lock_path.write_text("", encoding="utf-8")
            with mock.patch("lock.time.sleep"):
                with self.assertRaises(lock_mod.LockContentionError) as ctx2:
                    lock_mod.acquire_lock(s_dir, owner="contender", now="2026-01-01T00:00:01Z")
            self.assertIsNone(ctx2.exception.holder)
            self.assertTrue(lock_path.exists())

            # 3) Aged 0-byte lock beyond grace window -> reclaimed as corrupt
            old_ts = time.time() - (lock_mod.IN_FLIGHT_GRACE_SECONDS + 5.0)
            os.utime(lock_path, (old_ts, old_ts))
            reclaimed = lock_mod.acquire_lock(s_dir, owner="reclaimer", now="2026-01-01T00:00:10Z")
            self.assertTrue(reclaimed["reclaimed_stale"])
            self.assertEqual(reclaimed["holder"]["owner"], "reclaimer")


class BudgetsAndLoopCountersTests(unittest.TestCase):
    def test_dispatch_and_wall_clock_caps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stk = state_mod.new_stack(
                "demo",
                "main",
                unattended=True,
                phase="LAYERS",
                active_layer_index=0,
                layers=[{"index": 0, "branch": "feat/a", "scope": "s", "pr": None, "status": "ACTIVE"}],
            )
            stk["budgets"]["max_dispatches_per_layer"] = 2
            stk["budgets"]["max_dispatches_per_run"] = 3
            stk["budgets"]["max_wall_clock_minutes"] = 10
            state_mod.save_stack(root, "demo", stk, now="2026-01-01T00:00:00Z")

            r1 = budgets_mod.record_dispatch(root, "demo", branch="feat/a", now="2026-01-01T00:01:00Z")
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["counters"]["run_started_at"], "2026-01-01T00:01:00Z")

            r2 = budgets_mod.record_dispatch(root, "demo", branch="feat/a", now="2026-01-01T00:02:00Z")
            self.assertFalse(r2["ok"])
            self.assertIn("max_dispatches_per_layer", r2["breached"])

            r3 = budgets_mod.record_dispatch(root, "demo", branch="feat/b", now="2026-01-01T00:12:00Z")
            self.assertIn("max_dispatches_per_run", r3["breached"])
            self.assertIn("max_wall_clock_minutes", r3["breached"])

            reset = budgets_mod.reset_budgets(root, "demo", now="2026-01-01T00:13:00Z")
            self.assertTrue(reset["ok"])
            self.assertEqual(reset["counters"]["dispatches_in_run"], 0)
            self.assertIsNone(reset["counters"]["run_started_at"])

    def test_loop_counters_persist_and_breach_at_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stk = state_mod.new_stack("demo", "main")
            state_mod.save_stack(root, "demo", stk)
            st = state_mod.new_state("r", "feat/a", "main", SHA_A, SHA_A)
            state_mod.save_state(root, "feat/a", st)

            p1 = budgets_mod.increment_loop_counter(root, counter="plan_redispatch", branch="feat/a", cap=1)
            self.assertTrue(p1["ok"])
            self.assertTrue(p1["at_cap"])
            p2 = budgets_mod.increment_loop_counter(root, counter="plan_redispatch", branch="feat/a", cap=1)
            self.assertFalse(p2["ok"])
            self.assertEqual(p2["status"], "BUDGET_EXCEEDED")

            c1 = budgets_mod.increment_loop_counter(root, counter="close_out_reinventory", stack_name="demo", cap=1)
            self.assertTrue(c1["ok"])
            c2 = budgets_mod.increment_loop_counter(root, counter="close_out_reinventory", stack_name="demo", cap=1)
            self.assertFalse(c2["ok"])

            s1 = budgets_mod.increment_loop_counter(root, counter="story_rerun", stack_name="demo")
            self.assertTrue(s1["ok"])
            self.assertTrue(s1["done"])
            s2 = budgets_mod.increment_loop_counter(root, counter="story_rerun", stack_name="demo")
            self.assertFalse(s2["ok"])
            self.assertEqual(s2["status"], "BUDGET_EXCEEDED")


class AttendDowngradeTests(unittest.TestCase):
    def test_attend_downgrades_stack_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stk = state_mod.new_stack("demo", "main", unattended=True)
            state_mod.save_stack(root, "demo", stk)

            r1 = state_mod.downgrade_to_attended(root, stack_name="demo", now="2026-01-01T00:00:00Z")
            self.assertTrue(r1["changed"])
            self.assertFalse(r1["unattended"])
            reloaded = state_mod.load_stack(root, "demo")
            self.assertNotIn("unattended", reloaded)
            decisions = (paths_mod.stack_dir(root, "demo") / "decisions.md").read_text(encoding="utf-8")
            self.assertIn("Reply: attend", decisions)

            r2 = state_mod.downgrade_to_attended(root, stack_name="demo", now="2026-01-01T00:01:00Z")
            self.assertFalse(r2["changed"])

    def test_attend_downgrades_provisional_folder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prov = root / "stacks" / ".start.abc"
            prov.mkdir(parents=True)
            paths_mod.append_decision(
                prov / "decisions.md",
                "Start",
                "-",
                "/orchestrate unattended",
                "unattended opt-in confirmed",
                "opt-in",
                "none",
                now="2026-01-01T00:00:00Z",
            )
            self.assertTrue(state_mod.is_provisional_unattended(prov))
            res = state_mod.downgrade_to_attended(
                root, provisional_path=".start.abc", now="2026-01-01T00:01:00Z"
            )
            self.assertTrue(res["changed"])
            self.assertFalse(state_mod.is_provisional_unattended(prov))


class NearMissTests(unittest.TestCase):
    def test_opt_in_cases(self) -> None:
        for text in [
            "/orchestrate unattended build feature X",
            "$orchestrate UNATTENDED",
            "plugin:orchestrate unattended run it",
            "/agent-workflows:orchestrate unattended run it",
            "\n\nBuild feature X\nunattended\n\nMore details",
        ]:
            with self.subTest(text=text):
                res = nearmiss_mod.detect_unattended(text)
                self.assertEqual(res["status"], "opt_in")
                self.assertTrue(res["unattended"])
                self.assertIsNone(res["escalation"])

    def test_escalation_opt_in_and_precedence(self) -> None:
        cases = [
            ("/orchestrate stacked build feature X", False, "stacked", "command_opt_in"),
            ("$orchestrate FULL build feature X", False, "full", "command_opt_in"),
            ("plugin:orchestrate unattended stacked build X", True, "stacked", "command_opt_in"),
            ("/orchestrate stacked unattended build X", True, "stacked", "command_opt_in"),
            ("/orchestrate unattended full build X", True, "full", "command_opt_in"),
            ("/orchestrate full stacked build X", False, "full", "command_opt_in"),
            ("/orchestrate stacked full build X", False, "full", "command_opt_in"),
            ("stacked\nBuild feature X", False, "stacked", "standalone_first_paragraph"),
            ("full\nBuild feature X", False, "full", "standalone_first_paragraph"),
            ("unattended\nstacked\nBuild feature X", True, "stacked", "standalone_first_paragraph"),
            ("unattended full\nBuild feature X", True, "full", "standalone_first_paragraph"),
            ("stacked\nfull\nBuild feature X", False, "full", "standalone_first_paragraph"),
        ]
        for text, expected_unattended, expected_escalation, expected_reason in cases:
            with self.subTest(text=text):
                res = nearmiss_mod.detect_unattended(text)
                self.assertEqual(res["unattended"], expected_unattended)
                self.assertEqual(res["status"], "opt_in" if expected_unattended else "none")
                self.assertEqual(res["escalation"], expected_escalation)
                self.assertEqual(res["escalation_reason"], expected_reason)
                self.assertIsNotNone(res["escalation_matched_line"])

    def test_near_miss_cases(self) -> None:
        for text in [
            "Please run unatended mode",
            "Run unnattended please",
            "Run un-attended",
            "Run un attended",
            "Build X unattended",
            "First paragraph.\n\nunattended in second paragraph\n\n## Answers\nYes",
        ]:
            with self.subTest(text=text):
                res = nearmiss_mod.detect_unattended(text)
                self.assertEqual(res["status"], "near_miss")
                self.assertFalse(res["unattended"])
                self.assertIsNone(res["escalation"])

    def test_false_positive_immunity(self) -> None:
        for text in [
            "Please pay attention to the attendee list and attendees.",
            "Track attendance for attentive students attending class.",
            "Users can attend and mark attended sessions.",
            "Keep unattached volumes and unattainable goals out of unnatural prose.",
            "Normal requirement.\n\n## Answers\nunattended\n",
            "Build a full stacked pipeline for analytics.",
            "/orchestrate build a full stack of widgets",
            "First paragraph.\n\nstacked\n\n## Answers\nYes",
            "Normal requirement.\n\n## Answers\nfull\n",
        ]:
            with self.subTest(text=text):
                res = nearmiss_mod.detect_unattended(text)
                self.assertEqual(res["status"], "none")
                self.assertFalse(res["unattended"])
                self.assertIsNone(res["escalation"])


class BootLocateReconcileDriftTests(unittest.TestCase):
    def test_locate_precedence_ambiguity_and_git_common_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            repo_common = str((Path(td) / "repo" / ".git").resolve())
            other_common = str((Path(td) / "other" / ".git").resolve())

            s1 = state_mod.new_stack(
                "alpha",
                "main",
                phase="LAYERS",
                active_layer_index=0,
                layers=[{"index": 0, "branch": "feat/a", "scope": "a", "pr": None, "status": "ACTIVE"}],
            )
            s2 = state_mod.new_stack(
                "beta",
                "main",
                git_common_dir=other_common,
                phase="LAYERS",
                active_layer_index=0,
                layers=[{"index": 0, "branch": "feat/b", "scope": "b", "pr": None, "status": "ACTIVE"}],
            )
            state_mod.save_stack(root, "alpha", s1)
            state_mod.save_stack(root, "beta", s2)

            # Archive dir should be ignored
            (root / "archive" / "20260101T000000Z-old" / "stack").mkdir(parents=True)
            (root / "archive" / "20260101T000000Z-old" / "stack" / "stack.json").write_text("{}", encoding="utf-8")

            # Match by current branch and backfill missing git_common_dir
            loc = boot_mod.locate(root, current_branch="feat/a", git_common_dir=repo_common)
            self.assertEqual(loc["status"], "LOCATED")
            self.assertEqual(loc["stack_name"], "alpha")
            self.assertTrue(loc["backfilled_git_common_dir"])
            self.assertEqual(state_mod.load_stack(root, "alpha")["git_common_dir"], repo_common)

            # Leading token conflict with active current branch -> AMBIGUOUS
            amb = boot_mod.locate(root, message="beta approve", current_branch="feat/a", git_common_dir=repo_common)
            self.assertEqual(amb["status"], "AMBIGUOUS")

            # Mismatched git_common_dir -> HALT
            halt = boot_mod.locate(root, message="beta approve", current_branch="main", git_common_dir=repo_common)
            self.assertEqual(halt["status"], "HALT")
            self.assertEqual(halt["reason"], "git_common_dir_mismatch")

            # Provisional path
            prov = root / "stacks" / ".start.999"
            prov.mkdir(parents=True)
            loc_prov = boot_mod.locate(root, message=".start.999 yes")
            self.assertEqual(loc_prov["status"], "PROVISIONAL")
            self.assertEqual(loc_prov["remainder"], "yes")

    def test_reconcile_sync_closed_halt_close_out_and_merged_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stk = state_mod.new_stack(
                "demo",
                "main",
                phase="LAYERS",
                active_layer_index=0,
                layers=[
                    {"index": 0, "branch": "feat/l1", "scope": "1", "pr": 10, "status": "ACTIVE"},
                    {"index": 1, "branch": "feat/l2", "scope": "2", "pr": None, "status": "PENDING"},
                ],
            )
            state_mod.save_stack(root, "demo", stk)
            st1 = state_mod.new_state("r", "feat/l1", "main", SHA_A, SHA_A, phase="RELEASED")
            state_mod.save_state(root, "feat/l1", st1)

            # Syncs l1 RELEASED -> advances active_layer_index to 1, flags merged_target_needs_update
            rec = boot_mod.reconcile(root, "demo", pr_states={10: "MERGED"})
            self.assertEqual(rec["status"], "OK")
            self.assertEqual(rec["stack"]["layers"][0]["status"], "RELEASED")
            self.assertEqual(rec["stack"]["active_layer_index"], 1)
            self.assertTrue(rec["merged_target_needs_update"])
            self.assertEqual(rec["merged_target_branch"], "feat/l1")

            # CLOSED layer with unmerged layer above -> HALT
            halt = boot_mod.reconcile(root, "demo", pr_states={10: "CLOSED"})
            self.assertEqual(halt["status"], "HALT")
            self.assertEqual(halt["reason"], "closed_layer_with_active_above")

            # PENDING -> ACTIVE when state.json exists
            st2 = state_mod.new_state("r", "feat/l2", "feat/l1", SHA_A, SHA_A, phase="PLANNING")
            state_mod.save_state(root, "feat/l2", st2)
            rec2 = boot_mod.reconcile(root, "demo", pr_states={10: "MERGED"})
            self.assertEqual(rec2["stack"]["layers"][1]["status"], "ACTIVE")

            # All layers RELEASED + MERGED/CLOSED -> CLOSE_OUT
            st2["lifecycle"]["phase"] = "RELEASED"
            state_mod.save_state(root, "feat/l2", st2)
            stk_now = state_mod.load_stack(root, "demo")
            stk_now["layers"][1]["pr"] = 11
            state_mod.save_stack(root, "demo", stk_now)
            rec3 = boot_mod.reconcile(root, "demo", pr_states={10: "MERGED", 11: "CLOSED"})
            self.assertEqual(rec3["status"], "OK")
            self.assertEqual(rec3["stack"]["phase"], "CLOSE_OUT")

    def test_reconcile_forwards_worktree_to_gh_pr_view(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            wt = Path(td) / "repo-wt"
            wt.mkdir()
            stk = state_mod.new_stack(
                "demo",
                "main",
                phase="LAYERS",
                active_layer_index=None,
                layers=[
                    {"index": 0, "branch": "feat/l1", "scope": "1", "pr": 42, "status": "RELEASED"},
                ],
            )
            state_mod.save_stack(root, "demo", stk)

            fake_proc = subprocess.CompletedProcess(
                args=["gh", "pr", "view", "42", "--json", "state,url"],
                returncode=0,
                stdout=json.dumps({"state": "OPEN", "url": "https://example.test/pr/42"}),
                stderr="",
            )
            with mock.patch("boot.subprocess.run", return_value=fake_proc) as run_mock:
                res = boot_mod.reconcile(root, "demo", worktree=wt)
            self.assertEqual(res["status"], "OK")
            self.assertEqual(run_mock.call_args.kwargs["cwd"], str(wt))

            # Verify ctl.py --worktree forwards worktree into boot.reconcile
            with (
                mock.patch("ctl.reconcile", return_value={"status": "OK"}) as rec_mock,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = ctl_mod.main(
                    ["--state-root", str(root), "--worktree", str(wt), "boot", "reconcile", "--stack", "demo"]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(rec_mock.call_args.kwargs["worktree"], str(wt))

    def test_drift_checks_0_through_5_in_temp_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            repo = Path(td) / "repo"
            base_sha = _init_temp_git_repo(repo)
            _git(repo, "checkout", "-b", "feat/work")

            stk = state_mod.new_stack(
                "demo",
                "main",
                phase="LAYERS",
                active_layer_index=0,
                layers=[{"index": 0, "branch": "feat/work", "scope": "w", "pr": None, "status": "ACTIVE"}],
            )
            state_mod.save_stack(root, "demo", stk)
            st = state_mod.new_state("repo", "feat/work", "main", base_sha, base_sha)
            st["gates"]["gate_1_plan_approved"] = True
            st["lifecycle"]["phase"] = "IMPLEMENTING"
            st["lifecycle"]["pass"] = "fix"
            state_mod.save_state(root, "feat/work", st)

            # Clean pass -> check 5 resume mapping
            ok = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(ok["status"], "OK")
            self.assertEqual(ok["resume_step"], "A1-fix")

            # Check 0: modified tracked file -> HALT
            (repo / "README.md").write_text("modified\n", encoding="utf-8")
            d0_mod = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d0_mod["status"], "HALT")
            self.assertEqual(d0_mod["check"], 0)
            _git(repo, "checkout", "--", "README.md")

            # Check 0: untracked file -> HALT
            (repo / "untracked.txt").write_text("x\n", encoding="utf-8")
            d0_untracked = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d0_untracked["status"], "HALT")
            self.assertEqual(d0_untracked["check"], 0)
            (repo / "untracked.txt").unlink()

            # Check 0: in-progress MERGE_HEAD and rebase-merge -> HALT
            (repo / ".git" / "MERGE_HEAD").write_text(base_sha + "\n", encoding="utf-8")
            d0_merge = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d0_merge["status"], "HALT")
            self.assertEqual(d0_merge["reason"], "in_progress_git_operation")
            (repo / ".git" / "MERGE_HEAD").unlink()
            (repo / ".git" / "rebase-merge").mkdir()
            d0_rebase = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d0_rebase["status"], "HALT")
            self.assertEqual(d0_rebase["reason"], "in_progress_git_operation")
            (repo / ".git" / "rebase-merge").rmdir()

            # Check 1: wrong branch & detached HEAD
            _git(repo, "checkout", "main")
            d1_wrong = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d1_wrong["status"], "HALT")
            self.assertEqual(d1_wrong["reason"], "wrong_branch")
            _git(repo, "checkout", "--detach", "HEAD")
            d1_detach = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d1_detach["status"], "HALT")
            self.assertTrue(d1_detach["detached_head"])
            _git(repo, "checkout", "feat/work")

            # Check 3a: ancestor moved tip in IMPLEMENTING adopts new tip
            (repo / "a.txt").write_text("1\n", encoding="utf-8")
            _git(repo, "add", "a.txt")
            _git(repo, "commit", "-m", "step commit")
            new_tip = _git(repo, "rev-parse", "HEAD")
            d3a = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d3a["status"], "OK")
            self.assertTrue(d3a["tip_adopted"])
            self.assertEqual(state_mod.load_state(root, "feat/work")["git_anchor"]["branch_tip_sha"], new_tip)

            # Check 3b: moved tip outside IMPLEMENTING halts with --cherry-mark commits
            st_audit = state_mod.load_state(root, "feat/work")
            st_audit["lifecycle"]["phase"] = "AUDITING"
            state_mod.save_state(root, "feat/work", st_audit)
            (repo / "b.txt").write_text("2\n", encoding="utf-8")
            _git(repo, "add", "b.txt")
            _git(repo, "commit", "-m", "unexpected commit")
            d3b = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d3b["status"], "HALT")
            self.assertEqual(d3b["reason"], "tip_moved")
            self.assertFalse(d3b["old_tip_missing"])
            self.assertTrue(len(d3b["commits"]) >= 1)

            # Update tip so we can test Check 4 (NEEDS_REBASE + unpushed trunk)
            st_audit["git_anchor"]["branch_tip_sha"] = _git(repo, "rev-parse", "HEAD")
            state_mod.save_state(root, "feat/work", st_audit)
            _git(repo, "update-ref", "refs/remotes/origin/main", base_sha)
            _git(repo, "checkout", "main")
            (repo / "trunk.txt").write_text("t\n", encoding="utf-8")
            _git(repo, "add", "trunk.txt")
            _git(repo, "commit", "-m", "trunk advance")
            _git(repo, "checkout", "feat/work")
            d4 = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d4["status"], "NEEDS_REBASE")
            self.assertFalse(d4["base_in_sync"])
            self.assertFalse(d4["upstream_rewritten"])
            self.assertEqual(len(d4["unpushed_trunk_commits"]), 1)

            # Check 4: upstream rewritten (base_sha no longer ancestor of main)
            _git(repo, "checkout", "main")
            _git(repo, "commit", "--amend", "-m", "rewritten trunk")
            _git(repo, "checkout", "feat/work")
            # Force base_sha to an amended orphan commit not on main
            _git(repo, "checkout", "-b", "tmp-orphan", base_sha)
            (repo / "orphan.txt").write_text("o\n", encoding="utf-8")
            _git(repo, "add", "orphan.txt")
            _git(repo, "commit", "-m", "orphan base")
            orphan_sha = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "feat/work")
            st_audit["git_anchor"]["base_sha"] = orphan_sha
            state_mod.save_state(root, "feat/work", st_audit)
            d4_rewritten = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d4_rewritten["status"], "NEEDS_REBASE")
            self.assertTrue(d4_rewritten["upstream_rewritten"])

            # Missing old tip -> old_tip_missing
            st_missing = state_mod.load_state(root, "feat/work")
            st_missing["git_anchor"]["branch_tip_sha"] = SHA_C
            state_mod.save_state(root, "feat/work", st_missing)
            d3_missing = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(d3_missing["status"], "HALT")
            self.assertTrue(d3_missing["old_tip_missing"])

            # Check 4: missing target_branch (git merge-base exit 128) raises ControlPlaneError
            st_bad_target = state_mod.load_state(root, "feat/work")
            st_bad_target["git_anchor"]["branch_tip_sha"] = _git(repo, "rev-parse", "HEAD")
            st_bad_target["git_anchor"]["target_branch"] = "nonexistent-branch"
            state_mod.save_state(root, "feat/work", st_bad_target)
            with self.assertRaises(paths_mod.ControlPlaneError):
                boot_mod.drift_check(root, "demo", worktree=repo)

            # Check 4: non-0/1 exit code on second merge-base check raises ControlPlaneError
            calls = [
                subprocess.CompletedProcess(["git"], 1, "", ""),
                subprocess.CompletedProcess(["git"], 128, "", "fatal: bad object"),
            ]
            with self.assertRaises(paths_mod.ControlPlaneError):
                boot_mod._check_base_sync(
                    lambda _args, _cwd: calls.pop(0),
                    repo,
                    {"target_branch": "main", "base_sha": base_sha},
                    [],
                    base_sha,
                    False,
                )

    def test_verify_resume_mapping_legacy_drift_and_normalize_step_id(self) -> None:
        self.assertEqual(boot_mod.PASS_TO_STEP["verify"], "A1-verify")
        self.assertEqual(boot_mod.normalize_step_id("A2"), "A1-verify")
        self.assertEqual(boot_mod.normalize_step_id("A2f"), "A1f")
        self.assertEqual(boot_mod.normalize_step_id("A1"), "A1")
        self.assertEqual(boot_mod.normalize_step_id("B"), "B")
        self.assertIsNone(boot_mod.normalize_step_id(None))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            repo = Path(td) / "repo"
            base_sha = _init_temp_git_repo(repo)
            _git(repo, "checkout", "-b", "feat/legacy")

            stk = state_mod.new_stack(
                "demo",
                "main",
                phase="LAYERS",
                active_layer_index=0,
                layers=[{"index": 0, "branch": "feat/legacy", "scope": "s", "pr": None, "status": "ACTIVE"}],
            )
            state_mod.save_stack(root, "demo", stk)

            # Persisted legacy pass="validate" resumes as verify -> A1-verify
            legacy_validate = state_mod.new_state("repo", "feat/legacy", "main", base_sha, base_sha)
            legacy_validate["gates"]["gate_1_plan_approved"] = True
            legacy_validate["lifecycle"]["phase"] = "IMPLEMENTING"
            legacy_validate["lifecycle"]["pass"] = "validate"
            paths_mod.atomic_write_json(paths_mod.branch_dir(root, "feat/legacy") / "state.json", legacy_validate)

            res_verify = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(res_verify["status"], "OK")
            self.assertEqual(res_verify["resume_pass"], "verify")
            self.assertEqual(res_verify["resume_step"], "A1-verify")

            # Persisted legacy pending_step="A2f" (no pass) resumes as short -> A1f
            legacy_a2f = state_mod.new_state("repo", "feat/legacy", "main", base_sha, base_sha)
            legacy_a2f["gates"]["gate_1_plan_approved"] = True
            legacy_a2f["lifecycle"]["phase"] = "IMPLEMENTING"
            legacy_a2f["lifecycle"].pop("pass")
            legacy_a2f["pending_step"] = "A2f"
            paths_mod.atomic_write_json(paths_mod.branch_dir(root, "feat/legacy") / "state.json", legacy_a2f)

            res_short = boot_mod.drift_check(root, "demo", worktree=repo)
            self.assertEqual(res_short["status"], "OK")
            self.assertEqual(res_short["resume_pass"], "short")
            self.assertEqual(res_short["resume_step"], "A1f")


class ArchiveAndStatusTests(unittest.TestCase):
    def test_archive_moves_stack_and_branches_prunes_parents_and_handles_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stk = state_mod.new_stack(
                "demo",
                "main",
                layers=[{"index": 0, "branch": "feat/sub/a", "scope": "a", "pr": 1, "status": "RELEASED"}],
            )
            state_mod.save_stack(root, "demo", stk)
            lock_mod.acquire_lock(paths_mod.stack_dir(root, "demo"), owner="s1")
            st = state_mod.new_state("r", "feat/sub/a", "main", SHA_A, SHA_A)
            state_mod.save_state(root, "feat/sub/a", st)

            res = archive_mod.archive_stack(root, "demo", now="2026-01-01T12:00:00Z")
            arch_dir = Path(res["archive_dir"])
            self.assertTrue((arch_dir / "stack" / "stack.json").is_file())
            self.assertFalse((arch_dir / "stack" / ".lock").exists())
            self.assertTrue((arch_dir / "branches" / "feat" / "sub" / "a" / "state.json").is_file())
            self.assertFalse((root / "feat").exists())
            self.assertEqual(boot_mod.locate(root, stack_name="demo")["status"], "NOT_FOUND")

            # Same-second collision creates -1 suffix
            state_mod.save_stack(root, "demo", stk)
            res2 = archive_mod.archive_stack(root, "demo", now="2026-01-01T12:00:00Z")
            self.assertTrue(Path(res2["archive_dir"]).name.endswith("-1"))

    def test_status_is_strictly_read_only_and_formats_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stk = state_mod.new_stack(
                "demo",
                "main",
                unattended=True,
                phase="LAYERS",
                active_layer_index=0,
                layers=[{"index": 0, "branch": "feat/a", "scope": "a", "pr": None, "status": "ACTIVE"}],
            )
            state_mod.save_stack(root, "demo", stk)
            st = state_mod.new_state("r", "feat/a", "main", SHA_A, SHA_A)
            state_mod.save_state(root, "feat/a", st)
            (root / "stacks" / ".start.xyz").mkdir(parents=True)
            (root / "archive" / "20260101T000000Z-old").mkdir(parents=True)

            def _snapshot() -> dict[str, int]:
                return {
                    str(p.relative_to(root)): p.stat().st_mtime_ns
                    for p in sorted(root.rglob("*"))
                }

            before = _snapshot()
            overview = status_mod.get_status(root, current_branch="feat/a")
            detail = status_mod.get_status(root, stack_name="demo")
            after = _snapshot()

            self.assertEqual(before, after)
            self.assertEqual(overview["archive_count"], 1)
            self.assertEqual(len(overview["provisionals"]), 1)
            self.assertIn("demo", status_mod.format_status_text(overview))
            self.assertIn("feat/a", status_mod.format_status_text(detail))


class CLISubprocessSmokeTests(unittest.TestCase):
    def _run_ctl(self, cwd: Path, state_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CTL_PATH), "--state-root", str(state_root), *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_end_to_end_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td) / "arbitrary-cwd"
            cwd.mkdir()
            s_root = Path(td) / "state-root"

            # stack init defaults to STACK_DECOMPOSITION; retired --phase ANALYSIS rejected
            r_bad_phase = self._run_ctl(
                cwd, s_root, "stack", "init", "--stack", "bad", "--trunk", "main", "--phase", "ANALYSIS"
            )
            self.assertNotEqual(r_bad_phase.returncode, 0)
            r = self._run_ctl(cwd, s_root, "stack", "init", "--stack", "demo", "--trunk", "main", "--unattended")
            self.assertEqual(r.returncode, 0, r.stderr)
            init_stack = json.loads(r.stdout)["stack"]
            self.assertEqual(init_stack["stack_name"], "demo")
            self.assertEqual(init_stack["phase"], "STACK_DECOMPOSITION")

            # state init; retired --pass validate rejected
            r = self._run_ctl(
                cwd, s_root, "state", "init",
                "--branch", "feat/a", "--repo", "r", "--target", "main",
                "--base-sha", SHA_A, "--tip-sha", SHA_A,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            r_bad_pass = self._run_ctl(
                cwd, s_root, "state", "transition",
                "--branch", "feat/a", "--to", "IMPLEMENTING", "--pass", "validate", "--gate-1", "true",
            )
            self.assertNotEqual(r_bad_pass.returncode, 0)

            # Invalid transition (gate_1=False -> IMPLEMENTING) exits 1 and leaves disk unchanged
            r_bad = self._run_ctl(
                cwd, s_root, "state", "transition", "--branch", "feat/a", "--to", "IMPLEMENTING", "--pass", "plan"
            )
            self.assertEqual(r_bad.returncode, 1)
            self.assertEqual(json.loads(r_bad.stdout)["error_type"], "InvariantError")

            # Valid transition
            r_ok = self._run_ctl(
                cwd, s_root, "state", "transition",
                "--branch", "feat/a", "--to", "IMPLEMENTING", "--pass", "plan", "--gate-1", "true",
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)

            # Lock acquire -> second subprocess gets exit 3 LOCKED -> release exits 0
            r_l1 = self._run_ctl(cwd, s_root, "lock", "acquire", "--stack", "demo", "--owner", "run-1")
            self.assertEqual(r_l1.returncode, 0, r_l1.stderr)
            r_l2 = self._run_ctl(cwd, s_root, "lock", "acquire", "--stack", "demo", "--owner", "run-2")
            self.assertEqual(r_l2.returncode, 3)
            self.assertEqual(json.loads(r_l2.stdout)["status"], "LOCKED")
            r_rel = self._run_ctl(cwd, s_root, "lock", "release", "--stack", "demo", "--owner", "run-1")
            self.assertEqual(r_rel.returncode, 0, r_rel.stderr)

            # Budget increment
            r_bud = self._run_ctl(cwd, s_root, "budget", "increment", "--stack", "demo", "--branch", "feat/a")
            self.assertEqual(r_bud.returncode, 0, r_bud.stderr)
            self.assertEqual(json.loads(r_bud.stdout)["counters"]["dispatches_in_run"], 1)

            # attend
            r_att = self._run_ctl(cwd, s_root, "attend", "--stack", "demo")
            self.assertEqual(r_att.returncode, 0, r_att.stderr)
            self.assertTrue(json.loads(r_att.stdout)["changed"])

            # near-miss emits escalation alongside unattended status
            r_nm = self._run_ctl(cwd, s_root, "near-miss", "--text", "Build X unatended")
            self.assertEqual(r_nm.returncode, 0, r_nm.stderr)
            nm_payload = json.loads(r_nm.stdout)
            self.assertEqual(nm_payload["status"], "near_miss")
            self.assertIsNone(nm_payload["escalation"])
            r_esc = self._run_ctl(cwd, s_root, "near-miss", "--text", "/orchestrate unattended full build X")
            self.assertEqual(r_esc.returncode, 0, r_esc.stderr)
            esc_payload = json.loads(r_esc.stdout)
            self.assertEqual(esc_payload["status"], "opt_in")
            self.assertEqual(esc_payload["escalation"], "full")

            # status (text and json)
            r_st_txt = self._run_ctl(cwd, s_root, "status")
            self.assertEqual(r_st_txt.returncode, 0, r_st_txt.stderr)
            self.assertIn("demo", r_st_txt.stdout)
            r_st_json = self._run_ctl(cwd, s_root, "status", "--stack", "demo", "--json")
            self.assertEqual(r_st_json.returncode, 0, r_st_json.stderr)
            self.assertEqual(json.loads(r_st_json.stdout)["stack_name"], "demo")

            # archive
            r_arch = self._run_ctl(cwd, s_root, "archive", "--stack", "demo")
            self.assertEqual(r_arch.returncode, 0, r_arch.stderr)
            self.assertEqual(json.loads(r_arch.stdout)["status"], "OK")


if __name__ == "__main__":
    unittest.main()
