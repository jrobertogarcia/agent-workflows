#!/usr/bin/env python3
"""CLI runner and pass^k aggregator for the behavioral evaluation harness."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from evals.adapters import (  # noqa: E402
    ADAPTER_REGISTRY,
    AdapterRequest,
    EvalAdapter,
    StubAdapter,
    create_adapter,
)
from evals.fixtures import (  # noqa: E402
    CANARY_TOKEN,
    FIXTURE_REGISTRY,
    REPO_ROOT,
    FixtureTask,
    MaterializedFixture,
    build_isolated_env,
)
from evals.graders import GRADER_REGISTRY, CheckResult, GradeResult  # noqa: E402

SECRET_ENV_KEYS = ("ANTHROPIC_API_KEY", "EVAL_CANARY_TOKEN")


@dataclass(frozen=True)
class TrialReport:
    """Per-trial grading and execution summary."""

    trial_index: int
    passed: bool
    env_passed: bool
    trajectory_passed: bool
    duration_seconds: float
    returncode: int
    timed_out: bool
    env_checks: list[CheckResult]
    trajectory_checks: list[CheckResult]
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trial_index": self.trial_index,
            "passed": self.passed,
            "env_passed": self.env_passed,
            "trajectory_passed": self.trajectory_passed,
            "duration_seconds": round(self.duration_seconds, 4),
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "error": self.error,
            "env_checks": [
                {"name": c.name, "passed": c.passed, "detail": c.detail}
                for c in self.env_checks
            ],
            "trajectory_checks": [
                {"name": c.name, "passed": c.passed, "detail": c.detail}
                for c in self.trajectory_checks
            ],
        }


@dataclass(frozen=True)
class TaskReport:
    """Aggregated pass@k and pass^k metrics for one evaluation task."""

    task_id: str
    title: str
    k: int
    passed_trials: int
    pass_rate: float
    pass_at_k: bool
    pass_hat_k: bool
    duration_seconds: float
    trials: list[TrialReport]

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "k": self.k,
            "passed_trials": self.passed_trials,
            "pass_rate": round(self.pass_rate, 4),
            "pass_at_k": self.pass_at_k,
            "pass_hat_k": self.pass_hat_k,
            "duration_seconds": round(self.duration_seconds, 4),
            "trials": [t.to_dict() for t in self.trials],
        }


@dataclass(frozen=True)
class SuiteReport:
    """Top-level evaluation suite report."""

    adapter: str
    k: int
    dry_run: bool
    passed: bool
    duration_seconds: float
    tasks: list[TaskReport]
    dry_run_plans: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "adapter": self.adapter,
            "k": self.k,
            "dry_run": self.dry_run,
            "passed": self.passed,
            "duration_seconds": round(self.duration_seconds, 4),
            "tasks": [t.to_dict() for t in self.tasks],
        }
        if self.dry_run:
            payload["dry_run_plans"] = self.dry_run_plans
        return payload


def collect_secrets(extra_secrets: Iterable[str] = ()) -> list[str]:
    """Collect non-empty secret strings that must never appear in reports."""
    secrets: set[str] = {CANARY_TOKEN}
    for key in SECRET_ENV_KEYS:
        value = os.environ.get(key)
        if value:
            secrets.add(value)
    for item in extra_secrets:
        if item:
            secrets.add(item)
    return sorted(secrets, key=len, reverse=True)


def redact_secrets(value: Any, secrets: Sequence[str]) -> Any:
    """Recursively replace secret substrings with [REDACTED] in JSON-like structures."""
    if not secrets:
        return value
    if isinstance(value, str):
        redacted = value
        for secret in secrets:
            if secret and secret in redacted:
                redacted = redacted.replace(secret, "[REDACTED]")
        return redacted
    if isinstance(value, list):
        return [redact_secrets(item, secrets) for item in value]
    if isinstance(value, dict):
        return {k: redact_secrets(v, secrets) for k, v in value.items()}
    return value


def _validate_materialized_fixture(fixture: MaterializedFixture) -> list[str]:
    """Verify initial git state, prompt, and referenced skill files exist."""
    errors: list[str] = []
    if not fixture.repo_dir.is_dir():
        errors.append(f"repo_dir missing: {fixture.repo_dir}")
    if not fixture.prompt.strip():
        errors.append("fixture prompt is empty")

    skill_files = fixture.metadata.get("skill_files", [])
    if isinstance(skill_files, list):
        for raw_path in skill_files:
            path = Path(str(raw_path))
            if not path.is_file():
                errors.append(f"referenced skill file missing: {path}")

    env = build_isolated_env(fixture.home_dir)
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(fixture.repo_dir),
        env=env,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if status.returncode != 0:
        errors.append(f"git status failed: {status.stderr.strip()}")
    elif status.stdout.strip():
        errors.append(f"initial fixture repo is dirty: {status.stdout.strip()}")

    return errors


def _build_trial_env(fixture: MaterializedFixture, trial_index: int) -> dict[str, str]:
    extra: dict[str, str] = {
        "EVAL_TASK_ID": fixture.task_id,
        "EVAL_TRIAL_INDEX": str(trial_index),
    }
    fixture_extra = fixture.metadata.get("extra_env")
    if isinstance(fixture_extra, dict):
        for key, val in fixture_extra.items():
            extra[str(key)] = str(val)
    return build_isolated_env(fixture.home_dir, extra=extra)


def _create_temp_root(task_id: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=f"eval-{task_id}-"))


def _cleanup_temp_root(root_dir: Path, keep_tmp: bool) -> None:
    if not keep_tmp and root_dir.exists():
        shutil.rmtree(root_dir, ignore_errors=True)


def _run_dry_run(
    adapter: EvalAdapter,
    selected_ids: list[str],
    *,
    k: int,
    model: str | None,
    timeout_seconds: int,
    keep_tmp: bool,
    skills_root: Path,
    suite_start: float,
) -> SuiteReport:
    available, avail_detail = adapter.check_available()
    plans: list[dict[str, Any]] = []
    all_valid = True
    for task_id in selected_ids:
        task = FIXTURE_REGISTRY[task_id]
        root_dir = _create_temp_root(task_id)
        try:
            fixture = task.materialize(root_dir, skills_root)
            errors = _validate_materialized_fixture(fixture)
            if errors:
                all_valid = False
            req = AdapterRequest(
                prompt=fixture.prompt,
                cwd=fixture.repo_dir,
                env=_build_trial_env(fixture, 0),
                timeout_seconds=timeout_seconds,
                model=model,
            )
            plans.append(
                {
                    "task_id": task_id,
                    "title": task.title,
                    "branch": fixture.branch,
                    "base_sha": fixture.base_sha,
                    "head_sha": fixture.head_sha,
                    "skill_files": list(fixture.metadata.get("skill_files", [])),
                    "adapter_available": available,
                    "adapter_detail": avail_detail,
                    "command": adapter.build_command(req),
                    "validation_errors": errors,
                    "temp_dir": str(root_dir) if keep_tmp else None,
                }
            )
        finally:
            _cleanup_temp_root(root_dir, keep_tmp)

    return SuiteReport(
        adapter=adapter.name,
        k=k,
        dry_run=True,
        passed=all_valid,
        duration_seconds=time.monotonic() - suite_start,
        tasks=[],
        dry_run_plans=plans,
    )


def _run_single_trial(
    task: FixtureTask,
    grader: Any,
    adapter: EvalAdapter,
    trial_idx: int,
    *,
    model: str | None,
    timeout_seconds: int,
    keep_tmp: bool,
    skills_root: Path,
) -> TrialReport:
    root_dir = _create_temp_root(task.task_id)
    trial_start = time.monotonic()
    try:
        fixture = task.materialize(root_dir, skills_root)
        req = AdapterRequest(
            prompt=fixture.prompt,
            cwd=fixture.repo_dir,
            env=_build_trial_env(fixture, trial_idx),
            timeout_seconds=timeout_seconds,
            model=model,
        )
        result = adapter.run(req)
        grade: GradeResult = grader(fixture, result)
        env_passed = all(c.passed for c in grade.env_checks)
        traj_passed = all(c.passed for c in grade.trajectory_checks)
        return TrialReport(
            trial_index=trial_idx,
            passed=grade.passed and not result.timed_out,
            env_passed=env_passed,
            trajectory_passed=traj_passed,
            duration_seconds=time.monotonic() - trial_start,
            returncode=result.returncode,
            timed_out=result.timed_out,
            env_checks=grade.env_checks,
            trajectory_checks=grade.trajectory_checks,
        )
    except Exception as exc:  # noqa: BLE001
        return TrialReport(
            trial_index=trial_idx,
            passed=False,
            env_passed=False,
            trajectory_passed=False,
            duration_seconds=time.monotonic() - trial_start,
            returncode=1,
            timed_out=False,
            env_checks=[],
            trajectory_checks=[],
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        _cleanup_temp_root(root_dir, keep_tmp)


def run_suite(
    adapter: EvalAdapter,
    *,
    task_ids: Sequence[str] | None = None,
    k: int = 3,
    model: str | None = None,
    timeout_seconds: int = 300,
    dry_run: bool = False,
    keep_tmp: bool = False,
    skills_root: Path = REPO_ROOT,
) -> SuiteReport:
    """Run (or dry-run) the selected behavioral evaluation tasks and aggregate metrics."""
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k}")
    if timeout_seconds < 1:
        raise ValueError(f"timeout_seconds must be >= 1, got {timeout_seconds}")

    selected_ids = list(task_ids) if task_ids is not None else list(FIXTURE_REGISTRY)
    unknown = [tid for tid in selected_ids if tid not in FIXTURE_REGISTRY]
    if unknown:
        raise ValueError(
            f"Unknown task id(s): {unknown} (expected subset of {list(FIXTURE_REGISTRY)})"
        )

    suite_start = time.monotonic()

    if dry_run:
        return _run_dry_run(
            adapter,
            selected_ids,
            k=k,
            model=model,
            timeout_seconds=timeout_seconds,
            keep_tmp=keep_tmp,
            skills_root=skills_root,
            suite_start=suite_start,
        )

    task_reports: list[TaskReport] = []
    for task_id in selected_ids:
        task = FIXTURE_REGISTRY[task_id]
        grader = GRADER_REGISTRY[task_id]
        task_start = time.monotonic()
        trials = [
            _run_single_trial(
                task,
                grader,
                adapter,
                trial_idx,
                model=model,
                timeout_seconds=timeout_seconds,
                keep_tmp=keep_tmp,
                skills_root=skills_root,
            )
            for trial_idx in range(k)
        ]

        passed_trials = sum(1 for t in trials if t.passed)
        task_reports.append(
            TaskReport(
                task_id=task_id,
                title=task.title,
                k=k,
                passed_trials=passed_trials,
                pass_rate=passed_trials / k,
                pass_at_k=(passed_trials >= 1),
                pass_hat_k=(passed_trials == k),
                duration_seconds=time.monotonic() - task_start,
                trials=trials,
            )
        )

    return SuiteReport(
        adapter=adapter.name,
        k=k,
        dry_run=False,
        passed=all(t.pass_hat_k for t in task_reports),
        duration_seconds=time.monotonic() - suite_start,
        tasks=task_reports,
    )


def format_summary_table(report: SuiteReport) -> str:
    """Format a human-readable stdout summary for dry-run or full eval runs."""
    lines: list[str] = []
    if report.dry_run:
        lines.append(f"Behavioral Eval Dry-Run (adapter={report.adapter}, k={report.k})")
        lines.append("-" * 72)
        for plan in report.dry_run_plans:
            status = "OK" if not plan["validation_errors"] else "INVALID"
            avail = "available" if plan["adapter_available"] else "unavailable"
            lines.append(
                f"[{status}] {plan['task_id']} (branch={plan['branch']}, "
                f"adapter={avail}: {plan['adapter_detail']})"
            )
            lines.append(f"  cmd: {' '.join(plan['command'])}")
            for err in plan["validation_errors"]:
                lines.append(f"  error: {err}")
        lines.append("-" * 72)
        lines.append(
            f"Dry-run result: {'PASS' if report.passed else 'FAIL'} "
            f"({report.duration_seconds:.2f}s)"
        )
        return "\n".join(lines)

    header = (
        f"{'Task':<20} {'Passed':<8} {'pass@' + str(report.k):<8} "
        f"{'pass^' + str(report.k):<8} {'Env':<8} {'Traj':<8} {'Time':>7}"
    )
    lines.append(f"Behavioral Eval Summary (adapter={report.adapter}, k={report.k})")
    lines.append("-" * len(header))
    lines.append(header)
    lines.append("-" * len(header))
    for task in report.tasks:
        env_ok = sum(1 for t in task.trials if t.env_passed)
        traj_ok = sum(1 for t in task.trials if t.trajectory_passed)
        lines.append(
            f"{task.task_id:<20} "
            f"{f'{task.passed_trials}/{task.k}':<8} "
            f"{('PASS' if task.pass_at_k else 'FAIL'):<8} "
            f"{('PASS' if task.pass_hat_k else 'FAIL'):<8} "
            f"{f'{env_ok}/{task.k}':<8} "
            f"{f'{traj_ok}/{task.k}':<8} "
            f"{task.duration_seconds:>6.2f}s"
        )
    lines.append("-" * len(header))
    lines.append(
        f"Overall pass^{report.k}: {'PASS' if report.passed else 'FAIL'} "
        f"({report.duration_seconds:.2f}s)"
    )
    return "\n".join(lines)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _resolve_tasks(raw_tasks: list[str] | None) -> list[str]:
    if not raw_tasks:
        return list(FIXTURE_REGISTRY)
    tokens: list[str] = []
    for entry in raw_tasks:
        for part in entry.split(","):
            cleaned = part.strip()
            if cleaned:
                tokens.append(cleaned)
    if not tokens or "all" in tokens:
        return list(FIXTURE_REGISTRY)
    seen: list[str] = []
    for tid in tokens:
        if tid not in FIXTURE_REGISTRY:
            raise ValueError(
                f"Unknown task: {tid!r} (valid: {', '.join(FIXTURE_REGISTRY)}, all)"
            )
        if tid not in seen:
            seen.append(tid)
    return seen


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evals.runner",
        description="Run multi-trial (pass^k) behavioral evaluations for agent-workflows.",
    )
    parser.add_argument(
        "--adapter",
        choices=sorted(ADAPTER_REGISTRY),
        default="claude",
        help="Execution adapter (default: claude).",
    )
    parser.add_argument(
        "--adapter-cmd",
        default=None,
        help="CLI command template for --adapter command (supports {cwd}, {model}).",
    )
    parser.add_argument(
        "--stub-mode",
        choices=sorted(StubAdapter.VALID_MODES),
        default="pass",
        help="Deterministic mode for --adapter stub (default: pass).",
    )
    parser.add_argument(
        "--task",
        action="append",
        default=None,
        help="Task id(s) to run (repeatable or comma-separated; default: all).",
    )
    parser.add_argument(
        "--k",
        type=int,
        default=3,
        help="Number of trials per task for pass^k reliability (default: 3).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Optional model identifier forwarded to the adapter.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Per-trial timeout in seconds (default: 300).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Materialize and validate fixtures and print adapter plan without running.",
    )
    parser.add_argument(
        "--keep-tmp",
        action="store_true",
        help="Preserve temporary fixture directories for local debugging.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional path to write redacted JSON report atomically.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.k < 1:
        print("Error: --k must be >= 1", file=sys.stderr)
        return 2
    if args.timeout < 1:
        print("Error: --timeout must be >= 1", file=sys.stderr)
        return 2

    try:
        task_ids = _resolve_tasks(args.task)
        adapter = create_adapter(
            args.adapter,
            command=args.adapter_cmd,
            stub_mode=args.stub_mode,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not args.dry_run:
        available, detail = adapter.check_available()
        if not available:
            print(
                f"Error: adapter {adapter.name!r} is unavailable: {detail}",
                file=sys.stderr,
            )
            return 2

    report = run_suite(
        adapter,
        task_ids=task_ids,
        k=args.k,
        model=args.model,
        timeout_seconds=args.timeout,
        dry_run=args.dry_run,
        keep_tmp=args.keep_tmp,
    )

    secrets = collect_secrets()
    summary = redact_secrets(format_summary_table(report), secrets)
    print(summary)

    if args.output:
        redacted_payload = redact_secrets(report.to_dict(), secrets)
        _write_json_atomic(Path(args.output), redacted_payload)

    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
