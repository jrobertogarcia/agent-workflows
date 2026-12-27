"""End-to-end fixture-repo state-machine replay tests for all 10 AC1 safety invariants."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CTL_PATH = ROOT / "skills" / "orchestrate" / "scripts" / "ctl.py"

STUB_GH_SCRIPT = """#!{python}
import json
import os
import subprocess
import sys
from pathlib import Path

log_path = Path(os.environ["STUB_GH_LOG"])
db_path = Path(os.environ["STUB_GH_DB"])
args = sys.argv[1:]

with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": args}}) + "\\n")

db = json.loads(db_path.read_text(encoding="utf-8")) if db_path.exists() else {{"prs": {{}}, "next": 1}}

def save():
    db_path.write_text(json.dumps(db), encoding="utf-8")

def current_head(branch):
    res = subprocess.run(["git", "rev-parse", f"refs/heads/{{branch}}"], capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""

if len(args) >= 2 and args[0] == "pr" and args[1] == "view":
    ref = args[2]
    pr = db["prs"].get(ref)
    if pr is None:
        sys.stderr.write(f"no pull requests found for branch {{ref}}\\n")
        sys.exit(1)
    print(json.dumps(pr))
    sys.exit(0)

if len(args) >= 2 and args[0] == "pr" and args[1] == "create":
    is_draft = "--draft" in args
    base = args[args.index("--base") + 1] if "--base" in args else "main"
    head = args[args.index("--head") + 1] if "--head" in args else ""
    title = args[args.index("--title") + 1] if "--title" in args else ""
    body = ""
    if "--body-file" in args:
        body = Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")
    elif "--body" in args:
        body = args[args.index("--body") + 1]
    num = db["next"]
    db["next"] += 1
    pr = {{
        "number": num,
        "state": "OPEN",
        "baseRefName": base,
        "headRefOid": current_head(head),
        "title": title,
        "body": body,
        "isDraft": is_draft,
        "url": f"https://github.com/acme/repo/pull/{{num}}",
    }}
    db["prs"][head] = pr
    save()
    print(pr["url"])
    sys.exit(0)

if len(args) >= 2 and args[0] == "pr" and args[1] == "edit":
    ref = args[2]
    pr = db["prs"].get(ref)
    if pr is None:
        sys.stderr.write("PR not found\\n")
        sys.exit(1)
    if "--title" in args:
        pr["title"] = args[args.index("--title") + 1]
    if "--body-file" in args:
        pr["body"] = Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")
    pr["headRefOid"] = current_head(ref)
    save()
    print(pr["url"])
    sys.exit(0)

sys.stderr.write(f"unsupported stub gh invocation: {{args}}\\n")
sys.exit(1)
"""


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, check=False)


class ReplayFixture:
    """Isolated bare origin.git, working clone, state_root, and stub gh binary."""

    def __init__(self, tmp_root: Path) -> None:
        self.root = tmp_root
        self.origin = tmp_root / "origin.git"
        self.work = tmp_root / "work"
        self.state_root = tmp_root / "state"
        self.bin_dir = tmp_root / "bin"
        self.gh_log = tmp_root / "gh.jsonl"
        self.gh_db = tmp_root / "gh_db.json"

        self.state_root.mkdir(parents=True)
        self.bin_dir.mkdir(parents=True)
        self._setup_git_repo()
        self._install_stub_gh()

    def _setup_git_repo(self) -> None:
        self.git(["init", "--bare", "-b", "main", str(self.origin)], cwd=self.root)
        self.git(["clone", str(self.origin), str(self.work)], cwd=self.root)
        self.git(["config", "user.name", "Test Bot"], cwd=self.work)
        self.git(["config", "user.email", "test@example.com"], cwd=self.work)
        self.git(["config", "commit.gpgsign", "false"], cwd=self.work)
        (self.work / "README.md").write_text("# Fixture Repo\n", encoding="utf-8")
        self.git(["add", "README.md"], cwd=self.work)
        self.git(["commit", "-m", "chore: initial commit"], cwd=self.work)
        self.git(["push", "-u", "origin", "main"], cwd=self.work)

    def _install_stub_gh(self) -> None:
        gh_path = self.bin_dir / "gh"
        gh_path.write_text(STUB_GH_SCRIPT.format(python=sys.executable), encoding="utf-8")
        gh_path.chmod(gh_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def git(self, args: list[str], cwd: Path | None = None) -> str:
        res = _run(["git", *args], cwd=cwd or self.work)
        if res.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")
        return res.stdout.strip()

    def patch_id(self, rev: str) -> str:
        diff = _run(["git", "show", rev], cwd=self.work)
        if diff.returncode != 0:
            raise AssertionError(f"git show {rev} failed: {diff.stderr or diff.stdout}")
        pid = subprocess.run(
            ["git", "patch-id", "--stable"],
            input=diff.stdout,
            cwd=str(self.work),
            capture_output=True,
            text=True,
            check=False,
        )
        if pid.returncode != 0 or not pid.stdout.strip():
            raise AssertionError(f"git patch-id failed for {rev}: {pid.stderr or pid.stdout}")
        return pid.stdout.strip().split()[0]

    def rev_parse(self, rev: str = "HEAD", cwd: Path | None = None) -> str:
        return self.git(["rev-parse", rev], cwd=cwd)

    def commit_file(self, rel_path: str, content: str, message: str, cwd: Path | None = None) -> str:
        target_dir = cwd or self.work
        file_path = target_dir / rel_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        self.git(["add", rel_path], cwd=target_dir)
        self.git(["commit", "-m", message], cwd=target_dir)
        return self.rev_parse("HEAD", cwd=target_dir)

    def ctl(
        self,
        args: list[str],
        *,
        now: str | None = None,
        worktree: Path | None = None,
        cwd: Path | None = None,
        expected_rc: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        cmd = [
            sys.executable,
            str(CTL_PATH),
            "--state-root",
            str(self.state_root),
            "--worktree",
            str(worktree or self.work),
        ]
        if now is not None:
            cmd.extend(["--now", now])
        cmd.extend(args)

        env = os.environ.copy()
        env["PATH"] = f"{self.bin_dir}{os.pathsep}{env.get('PATH', '')}"
        env["STUB_GH_LOG"] = str(self.gh_log)
        env["STUB_GH_DB"] = str(self.gh_db)

        res = _run(cmd, cwd=cwd or worktree or self.work, env=env)
        try:
            payload = json.loads(res.stdout) if res.stdout.strip() else {}
        except json.JSONDecodeError as exc:
            raise AssertionError(f"Non-JSON stdout from ctl.py {args}: {res.stdout!r}\nstderr: {res.stderr!r}") from exc

        if expected_rc is not None and res.returncode != expected_rc:
            raise AssertionError(
                f"ctl.py {args} exited {res.returncode} (expected {expected_rc})\n"
                f"stdout: {res.stdout}\nstderr: {res.stderr}"
            )
        return res.returncode, payload

    def read_gh_log(self) -> list[list[str]]:
        if not self.gh_log.exists():
            return []
        return [json.loads(line)["argv"] for line in self.gh_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def git_common_dir(self) -> str:
        return self.git(["rev-parse", "--path-format=absolute", "--git-common-dir"])

    def write_draft(self, branch: str, tip_sha: str, title: str, body: str, missing_links: str = "none") -> Path:
        path = self.state_root / branch / "pr-draft.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"Branch tip: {tip_sha}\nMissing links: {missing_links}\nTitle: {title}\n\n{body}\n",
            encoding="utf-8",
        )
        return path


def _append_roadblock(roadblocks_path: Path, ts: str, skill: str, tip_sha: str, reason: str) -> None:
    roadblocks_path.parent.mkdir(parents=True, exist_ok=True)
    with roadblocks_path.open("a", encoding="utf-8") as fh:
        fh.write(f"- {ts} {skill} {tip_sha}: {reason}\n")


def _evaluate_unattended_resolve_gate(
    fx: ReplayFixture,
    *,
    stack_name: str,
    branch: str | None,
    open_items: int,
    resolve_result: str,
    resolve_md_written: bool,
    ts: str,
) -> str:
    """Deterministic mirror of references/boot.md + references/resolve.md unattended resolve stop rules."""
    _, stack_payload = fx.ctl(["stack", "read", "--stack", stack_name], expected_rc=0)
    unattended = bool(stack_payload["stack"].get("unattended", False))
    if not unattended:
        return "ATTENDED"

    if open_items > 0 and (resolve_result in {"STOPPED", "TRANSIENT_TWICE"} or not resolve_md_written):
        rb_path = (
            fx.state_root / branch / "roadblocks.md"
            if branch
            else fx.state_root / "stacks" / stack_name / "roadblocks.md"
        )
        _append_roadblock(
            rb_path,
            ts,
            "resolve-open-items",
            fx.rev_parse("HEAD"),
            f"vacuous resolve failure ({resolve_result})",
        )
        return "STOP_AS_ATTENDED"

    if open_items == 0 or (resolve_result == "SETTLED" and resolve_md_written):
        if branch is not None:
            fx.ctl(
                ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "plan", "--gate-1", "true"],
                now=ts,
                expected_rc=0,
            )
        return "AUTO_APPROVED"

    return "STOP_AS_ATTENDED"


def _evaluate_a2_result(
    fx: ReplayFixture,
    *,
    stack_name: str,
    branch: str,
    a2_report_text: str,
    ts: str,
) -> str:
    """Deterministic mirror of references/boot.md + references/dispatch.md A2 FAIL-UNRELATED stop rules."""
    _, stack_payload = fx.ctl(["stack", "read", "--stack", stack_name], expected_rc=0)
    unattended = bool(stack_payload["stack"].get("unattended", False))
    result_match = re.search(r"^Result:\s*(\S+)\s*$", a2_report_text, re.MULTILINE)
    token = result_match.group(1) if result_match else ""
    has_not_run = bool(re.search(r"(?m)^Not run:\s*\S+", a2_report_text))

    if token == "FAIL-UNRELATED" and unattended and has_not_run:
        tip = fx.rev_parse("HEAD")
        fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "BLOCKED", "--tip-sha", tip],
            now=ts,
            expected_rc=0,
        )
        _append_roadblock(
            fx.state_root / branch / "roadblocks.md",
            ts,
            "validate-commit",
            tip,
            "A2 FAIL-UNRELATED with unverified Not run: entry in unattended mode",
        )
        return "BLOCKED"

    if token in {"PASS", "FAIL-UNRELATED"}:
        fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "AUDITING", "--tip-sha", fx.rev_parse("HEAD")],
            now=ts,
            expected_rc=0,
        )
        return "AUDITING"

    return "FAIL-IN-SCOPE"


class OrchestrateReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.fx = ReplayFixture(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # 1. Atomic state transitions & full lifecycle
    def test_atomic_state_transitions_full_lifecycle(self) -> None:
        fx = self.fx
        stack = "replay-life"
        branch = "feat/replay-life"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(
            [
                "stack", "init", "--stack", stack, "--trunk", "main",
                "--git-common-dir", fx.git_common_dir(), "--phase", "LAYERS",
                "--layers-json", json.dumps([{"index": 0, "branch": branch, "target": "main", "status": "ACTIVE"}]),
                "--active-layer-index", "0",
            ],
            now=t0,
            expected_rc=0,
        )
        _, br = fx.ctl(["branch", "create", "--branch", branch, "--trunk", "main"], now=t0, expected_rc=0)
        base_sha = br["base_sha"]

        fx.ctl(
            [
                "state", "init", "--branch", branch, "--repo", "work",
                "--target", "main", "--base-sha", base_sha, "--tip-sha", base_sha,
            ],
            now=t0,
            expected_rc=0,
        )

        # Gate 1 invariant: cannot enter IMPLEMENTING while gate_1 is false
        rc, err = fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING"],
            now=t0,
            expected_rc=1,
        )
        self.assertEqual(rc, 1)
        self.assertEqual(err["status"], "ERROR")

        # Gate 1 invariant: cannot enter IMPLEMENTING without --pass or with non-null approved_sha
        rc, err = fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--gate-1", "true"],
            now=t0,
            expected_rc=1,
        )
        self.assertEqual(rc, 1)
        self.assertEqual(err["status"], "ERROR")

        fx.ctl(["state", "transition", "--branch", branch, "--to", "WAITING_PLAN_APPROVAL"], now=t0, expected_rc=0)
        fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "plan", "--gate-1", "true"],
            now=t0,
            expected_rc=0,
        )

        tip_sha = fx.commit_file("app.py", "print('ok')\n", "feat: add app")
        fx.ctl(["state", "transition", "--branch", branch, "--to", "AUDITING", "--tip-sha", tip_sha], now=t0, expected_rc=0)
        fx.ctl(
            [
                "state", "transition", "--branch", branch, "--to", "WAITING_RELEASE_APPROVAL",
                "--approved-sha", tip_sha, "--last-verdict", "APPROVE",
            ],
            now=t0,
            expected_rc=0,
        )

        # Invariant: re-entering IMPLEMENTING with non-null approved_sha is rejected
        rc, err = fx.ctl(
            [
                "state", "transition", "--branch", branch, "--to", "IMPLEMENTING",
                "--pass", "fix", "--approved-sha", tip_sha,
            ],
            now=t0,
            expected_rc=1,
        )
        self.assertEqual(rc, 1)
        self.assertEqual(err["status"], "ERROR")

        # Boot drift checks: clean -> dirty -> moved tip
        _, drift_clean = fx.ctl(["boot", "drift", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(drift_clean["status"], "OK")

        dirty_file = fx.work / "scratch.tmp"
        dirty_file.write_text("dirty\n", encoding="utf-8")
        _, drift_dirty = fx.ctl(["boot", "drift", "--stack", stack], now=t0, expected_rc=3)
        self.assertEqual(drift_dirty["status"], "HALT")
        dirty_file.unlink()

        moved_sha = fx.commit_file("extra.py", "x = 1\n", "feat: extra")
        _, drift_moved = fx.ctl(["boot", "drift", "--stack", stack], now=t0, expected_rc=3)
        self.assertEqual(drift_moved["status"], "HALT")
        self.assertNotEqual(moved_sha, tip_sha)

        # Transitioning to RELEASED while gate_2_release_approved is False is rejected
        rc_rel, err_rel = fx.ctl(
            [
                "state", "transition", "--branch", branch, "--to", "RELEASED",
                "--tip-sha", moved_sha, "--approved-sha", moved_sha,
            ],
            now=t0,
            expected_rc=1,
        )
        self.assertEqual(rc_rel, 1)
        self.assertEqual(err_rel["status"], "ERROR")

        # Advance state to moved tip and release + archive
        fx.ctl(
            [
                "state", "transition", "--branch", branch, "--to", "RELEASED",
                "--tip-sha", moved_sha, "--approved-sha", moved_sha, "--gate-2", "true",
            ],
            now=t0,
            expected_rc=0,
        )
        _, arch = fx.ctl(["archive", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(arch["status"], "OK")

        # Zero .tmp leftovers anywhere in state_root
        tmp_leftovers = list(fx.state_root.rglob("*.tmp"))
        self.assertEqual(tmp_leftovers, [])

        # Boot locate ignores archived runs
        _, loc = fx.ctl(["boot", "locate", "--branch", branch, "--git-common-dir", fx.git_common_dir()], now=t0, expected_rc=0)
        self.assertEqual(loc["status"], "NOT_FOUND")

    # 2. Crash-resume counter persistence & interrupted committing-step reconciliation
    def test_crash_resume_counter_persistence(self) -> None:
        fx = self.fx
        stack = "replay-crash"
        branch = "feat/replay-crash"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(
            [
                "stack", "init", "--stack", stack, "--trunk", "main",
                "--git-common-dir", fx.git_common_dir(), "--phase", "LAYERS", "--unattended",
                "--layers-json", json.dumps([{"index": 0, "branch": branch, "target": "main", "status": "ACTIVE"}]),
                "--active-layer-index", "0",
            ],
            now=t0,
            expected_rc=0,
        )
        _, br = fx.ctl(["branch", "create", "--branch", branch, "--trunk", "main"], now=t0, expected_rc=0)
        base_sha = br["base_sha"]
        fx.ctl(
            [
                "state", "init", "--branch", branch, "--repo", "work",
                "--target", "main", "--base-sha", base_sha, "--tip-sha", base_sha, "--max-retries", "2",
            ],
            now=t0,
            expected_rc=0,
        )
        fx.ctl(["state", "transition", "--branch", branch, "--to", "WAITING_PLAN_APPROVAL"], now=t0, expected_rc=0)
        fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "plan", "--gate-1", "true"],
            now=t0,
            expected_rc=0,
        )

        # Mutate retries, loop counters, and budgets across separate subprocesses
        fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "fix", "--increment-retries"],
            now=t0,
            expected_rc=0,
        )
        fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "fix", "--increment-retries"],
            now=t0,
            expected_rc=0,
        )
        _, st = fx.ctl(["state", "read", "--branch", branch], now=t0, expected_rc=0)
        self.assertEqual(st["state"]["retries"]["count"], 2)
        self.assertEqual(st["state"]["retries"]["max_allowed"], 2)

        # Loop counters persist and breach at cap=1
        _, lp1 = fx.ctl(["loop", "increment", "--counter", "plan_redispatch", "--branch", branch, "--cap", "1"], now=t0, expected_rc=0)
        self.assertEqual(lp1["count"], 1)
        _, lp2 = fx.ctl(["loop", "increment", "--counter", "plan_redispatch", "--branch", branch, "--cap", "1"], now=t0, expected_rc=3)
        self.assertEqual(lp2["status"], "BUDGET_EXCEEDED")

        _, cl1 = fx.ctl(["loop", "increment", "--counter", "close_out_reinventory", "--stack", stack, "--cap", "1"], now=t0, expected_rc=0)
        self.assertEqual(cl1["count"], 1)
        _, cl2 = fx.ctl(["loop", "increment", "--counter", "close_out_reinventory", "--stack", stack, "--cap", "1"], now=t0, expected_rc=3)
        self.assertEqual(cl2["status"], "BUDGET_EXCEEDED")

        # Budget persists across restarts
        fx.ctl(["budget", "increment", "--stack", stack, "--branch", branch], now=t0, expected_rc=0)
        _, chk = fx.ctl(["budget", "check", "--stack", stack, "--branch", branch], now=t0, expected_rc=0)
        self.assertEqual(chk["counters"]["dispatches_in_run"], 1)
        self.assertEqual(chk["counters"]["dispatches_for_layer"], 1)

        # Simulate crash after committing step in IMPLEMENTING: HEAD advanced past branch_tip_sha
        new_tip = fx.commit_file("work.py", "a = 1\n", "feat: committed before crash")
        _, drift = fx.ctl(["boot", "drift", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(drift["status"], "OK")
        self.assertTrue(drift["tip_adopted"])
        _, st_after = fx.ctl(["state", "read", "--branch", branch], now=t0, expected_rc=0)
        self.assertEqual(st_after["state"]["git_anchor"]["branch_tip_sha"], new_tip)

    # 3. Lockfile contention and stale PID reclaim
    def test_lockfile_contention_and_stale_reclaim(self) -> None:
        fx = self.fx
        stack = "replay-lock"
        t0 = "2026-04-01T10:00:00Z"
        live_pid = os.getpid()

        fx.ctl(
            ["stack", "init", "--stack", stack, "--trunk", "main", "--git-common-dir", fx.git_common_dir()],
            now=t0,
            expected_rc=0,
        )

        # Session A acquires lock
        _, acq_a = fx.ctl(
            ["lock", "acquire", "--stack", stack, "--owner", "session-a", "--pid", str(live_pid)],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(acq_a["status"], "OK")

        # Session B gets LOCKED (exit 3)
        rc_b, acq_b = fx.ctl(
            ["lock", "acquire", "--stack", stack, "--owner", "session-b", "--pid", str(live_pid)],
            now=t0,
            expected_rc=3,
        )
        self.assertEqual(rc_b, 3)
        self.assertEqual(acq_b["status"], "LOCKED")

        # Session B cannot release Session A's lock
        rc_rel, _ = fx.ctl(
            ["lock", "release", "--stack", stack, "--owner", "session-b", "--pid", str(live_pid)],
            now=t0,
            expected_rc=3,
        )
        self.assertEqual(rc_rel, 3)

        # Read-only status succeeds while locked and preserves lock
        _, st = fx.ctl(["status", "--stack", stack, "--json"], now=t0, expected_rc=0)
        self.assertEqual(st["status"], "OK")
        _, lstat = fx.ctl(["lock", "status", "--stack", stack], now=t0, expected_rc=0)
        self.assertTrue(lstat["locked"])
        self.assertEqual(lstat["holder"]["owner"], "session-a")

        # Clean release hands off to Session B
        fx.ctl(["lock", "release", "--stack", stack, "--owner", "session-a", "--pid", str(live_pid)], now=t0, expected_rc=0)
        _, acq_b2 = fx.ctl(
            ["lock", "acquire", "--stack", stack, "--owner", "session-b", "--pid", str(live_pid)],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(acq_b2["status"], "OK")
        fx.ctl(["lock", "release", "--stack", stack, "--owner", "session-b", "--pid", str(live_pid)], now=t0, expected_rc=0)

        # Dead-PID lock is reclaimed
        dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
        dead_pid = dead_proc.pid
        dead_proc.wait()
        fx.ctl(
            ["lock", "acquire", "--stack", stack, "--owner", "crashed-session", "--pid", str(dead_pid)],
            now=t0,
            expected_rc=0,
        )
        _, reclaimed = fx.ctl(
            ["lock", "acquire", "--stack", stack, "--owner", "session-c", "--pid", str(live_pid)],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(reclaimed["status"], "OK")
        self.assertTrue(reclaimed["reclaimed_stale"])

    # 4. Vacuous resolve failure stops unattended Start and Gate 1
    def test_vacuous_resolve_failure_stops_unattended_start_and_gate1(self) -> None:
        fx = self.fx
        stack = "replay-resolve"
        branch = "feat/replay-resolve"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(
            [
                "stack", "init", "--stack", stack, "--trunk", "main",
                "--git-common-dir", fx.git_common_dir(), "--phase", "STACK_DECOMPOSITION", "--unattended",
            ],
            now=t0,
            expected_rc=0,
        )

        # Unattended Start: Open items: 2 + resolve STOPPED -> stops as attended, logs roadblock
        start_outcome = _evaluate_unattended_resolve_gate(
            fx, stack_name=stack, branch=None, open_items=2, resolve_result="STOPPED", resolve_md_written=False, ts=t0
        )
        self.assertEqual(start_outcome, "STOP_AS_ATTENDED")
        stack_rb = (fx.state_root / "stacks" / stack / "roadblocks.md").read_text(encoding="utf-8")
        self.assertIn("resolve-open-items", stack_rb)

        # Advance to Gate 1 on branch
        _, br = fx.ctl(["branch", "create", "--branch", branch, "--trunk", "main"], now=t0, expected_rc=0)
        fx.ctl(
            [
                "state", "init", "--branch", branch, "--repo", "work",
                "--target", "main", "--base-sha", br["base_sha"], "--tip-sha", br["base_sha"],
            ],
            now=t0,
            expected_rc=0,
        )
        fx.ctl(["state", "transition", "--branch", branch, "--to", "WAITING_PLAN_APPROVAL"], now=t0, expected_rc=0)

        # Unattended Gate 1: Open items: 2 + second transient without resolve.md -> stays WAITING_PLAN_APPROVAL
        g1_fail = _evaluate_unattended_resolve_gate(
            fx, stack_name=stack, branch=branch, open_items=2, resolve_result="TRANSIENT_TWICE", resolve_md_written=False, ts=t0
        )
        self.assertEqual(g1_fail, "STOP_AS_ATTENDED")
        _, st_hold = fx.ctl(["state", "read", "--branch", branch], now=t0, expected_rc=0)
        self.assertEqual(st_hold["state"]["lifecycle"]["phase"], "WAITING_PLAN_APPROVAL")
        self.assertFalse(st_hold["state"]["gates"]["gate_1_plan_approved"])
        branch_rb = (fx.state_root / branch / "roadblocks.md").read_text(encoding="utf-8")
        self.assertIn("resolve-open-items", branch_rb)

        # Contrast: non-vacuous Open items: 0 / SETTLED auto-approves to IMPLEMENTING
        g1_ok = _evaluate_unattended_resolve_gate(
            fx, stack_name=stack, branch=branch, open_items=0, resolve_result="SETTLED", resolve_md_written=True, ts=t0
        )
        self.assertEqual(g1_ok, "AUTO_APPROVED")
        _, st_go = fx.ctl(["state", "read", "--branch", branch], now=t0, expected_rc=0)
        self.assertEqual(st_go["state"]["lifecycle"]["phase"], "IMPLEMENTING")
        self.assertTrue(st_go["state"]["gates"]["gate_1_plan_approved"])

    # 5. FAIL-UNRELATED with Not run: stops unattended; verified & attended downgrade pass
    def test_fail_unrelated_not_run_stops_unattended_and_attend_downgrade(self) -> None:
        fx = self.fx
        stack = "replay-a2"
        branch = "feat/replay-a2"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(
            [
                "stack", "init", "--stack", stack, "--trunk", "main",
                "--git-common-dir", fx.git_common_dir(), "--phase", "LAYERS", "--unattended",
                "--layers-json", json.dumps([{"index": 0, "branch": branch, "target": "main", "status": "ACTIVE"}]),
                "--active-layer-index", "0",
            ],
            now=t0,
            expected_rc=0,
        )
        _, br = fx.ctl(["branch", "create", "--branch", branch, "--trunk", "main"], now=t0, expected_rc=0)
        fx.ctl(
            [
                "state", "init", "--branch", branch, "--repo", "work",
                "--target", "main", "--base-sha", br["base_sha"], "--tip-sha", br["base_sha"],
            ],
            now=t0,
            expected_rc=0,
        )
        fx.ctl(["state", "transition", "--branch", branch, "--to", "WAITING_PLAN_APPROVAL"], now=t0, expected_rc=0)
        fx.ctl(
            ["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "plan", "--gate-1", "true"],
            now=t0,
            expected_rc=0,
        )

        unverified_report = "Summary: integration check skipped\nNot run: integration-suite (no DB)\nResult: FAIL-UNRELATED\n"
        out1 = _evaluate_a2_result(fx, stack_name=stack, branch=branch, a2_report_text=unverified_report, ts=t0)
        self.assertEqual(out1, "BLOCKED")
        _, st_blk = fx.ctl(["state", "read", "--branch", branch], now=t0, expected_rc=0)
        self.assertEqual(st_blk["state"]["lifecycle"]["phase"], "BLOCKED")
        self.assertEqual(st_blk["state"]["lifecycle"]["blocked_from"], "IMPLEMENTING")
        self.assertIn("Not run:", (fx.state_root / branch / "roadblocks.md").read_text(encoding="utf-8"))

        # Contrast 1: verified FAIL-UNRELATED (no Not run:) passes to AUDITING in unattended mode
        fx.ctl(["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "verify"], now=t0, expected_rc=0)
        verified_report = "Summary: flake reproduced at base_sha\nResult: FAIL-UNRELATED\n"
        out2 = _evaluate_a2_result(fx, stack_name=stack, branch=branch, a2_report_text=verified_report, ts=t0)
        self.assertEqual(out2, "AUDITING")

        # Contrast 2: after `ctl.py attend`, even FAIL-UNRELATED with Not run: passes to AUDITING
        fx.ctl(["attend", "--stack", stack], now=t0, expected_rc=0)
        fx.ctl(["state", "transition", "--branch", branch, "--to", "IMPLEMENTING", "--pass", "verify"], now=t0, expected_rc=0)
        out3 = _evaluate_a2_result(fx, stack_name=stack, branch=branch, a2_report_text=unverified_report, ts=t0)
        self.assertEqual(out3, "AUDITING")

    # 6. Dispatch caps (12/layer, 30/run), wall-clock cap (90 min), and budget reset
    def test_dispatch_and_wall_clock_caps_and_reset(self) -> None:
        fx = self.fx
        stack = "replay-budget"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(
            ["stack", "init", "--stack", stack, "--trunk", "main", "--git-common-dir", fx.git_common_dir(), "--unattended"],
            now=t0,
            expected_rc=0,
        )

        # Layer cap: 12 dispatches on layer-a triggers BUDGET_EXCEEDED (exit 3)
        for idx in range(11):
            fx.ctl(["budget", "increment", "--stack", stack, "--branch", "feat/layer-a"], now=t0, expected_rc=0)
        rc, res = fx.ctl(["budget", "increment", "--stack", stack, "--branch", "feat/layer-a"], now=t0, expected_rc=3)
        self.assertEqual(rc, 3)
        self.assertEqual(res["status"], "BUDGET_EXCEEDED")
        self.assertIn("max_dispatches_per_layer", res["breached"])

        # Run cap: 30 total dispatches across layers triggers max_dispatches_per_run
        for _ in range(11):
            fx.ctl(["budget", "increment", "--stack", stack, "--branch", "feat/layer-b"], now=t0, expected_rc=0)
        for _ in range(6):
            fx.ctl(["budget", "increment", "--stack", stack, "--branch", "feat/layer-c"], now=t0, expected_rc=0)
        rc_run, res_run = fx.ctl(["budget", "increment", "--stack", stack, "--branch", "feat/layer-c"], now=t0, expected_rc=3)
        self.assertEqual(rc_run, 3)
        self.assertEqual(res_run["status"], "BUDGET_EXCEEDED")
        self.assertIn("max_dispatches_per_run", res_run["breached"])

        # Reset restores OK, then 90-minute wall-clock cap triggers BUDGET_EXCEEDED
        _, reset_res = fx.ctl(["budget", "reset", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(reset_res["status"], "OK")
        fx.ctl(["budget", "increment", "--stack", stack, "--branch", "feat/layer-a"], now=t0, expected_rc=0)
        rc_wall, res_wall = fx.ctl(
            ["budget", "check", "--stack", stack, "--branch", "feat/layer-a"],
            now="2026-04-01T11:30:00Z",
            expected_rc=3,
        )
        self.assertEqual(rc_wall, 3)
        self.assertEqual(res_wall["status"], "BUDGET_EXCEEDED")
        self.assertIn("max_wall_clock_minutes", res_wall["breached"])

        # Reset after wall-clock breach restores OK
        _, reset2 = fx.ctl(["budget", "reset", "--stack", stack], now="2026-04-01T11:31:00Z", expected_rc=0)
        self.assertEqual(reset2["status"], "OK")

    # 7. Pre-creation --draft in unattended mode and attended downgrade
    def test_pre_creation_draft_enforced_in_unattended_and_attended_downgrade(self) -> None:
        fx = self.fx
        stack = "replay-draft-pr"
        b1 = "feat/unattended-pr"
        b2 = "feat/attended-pr"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(
            ["stack", "init", "--stack", stack, "--trunk", "main", "--git-common-dir", fx.git_common_dir(), "--unattended"],
            now=t0,
            expected_rc=0,
        )

        # Layer 1 in unattended mode: gh pr create must receive --draft
        fx.ctl(["branch", "create", "--branch", b1, "--trunk", "main"], now=t0, expected_rc=0)
        tip1 = fx.commit_file("one.py", "ONE = 1\n", "feat: one")
        draft1 = fx.write_draft(b1, tip1, "feat: one", "## Why\nNeeded.\n\n## What\n- Add one.py")

        _, rel1 = fx.ctl(
            [
                "release", "run", "--stack", stack, "--branch", b1,
                "--target", "main", "--approved-sha", tip1, "--draft-file", str(draft1),
            ],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(rel1["status"], "OK")
        self.assertTrue(rel1["is_draft"])
        # Confirm pushed to bare origin.git
        self.assertEqual(fx.rev_parse(f"refs/heads/{b1}", cwd=fx.origin), tip1)

        create_calls = [argv for argv in fx.read_gh_log() if argv[:2] == ["pr", "create"]]
        self.assertEqual(len(create_calls), 1)
        self.assertIn("--draft", create_calls[0])

        # Downgrade stack to attended via `ctl.py attend`
        fx.ctl(["attend", "--stack", stack], now=t0, expected_rc=0)

        fx.ctl(["branch", "create", "--branch", b2, "--trunk", "main"], now=t0, expected_rc=0)
        tip2 = fx.commit_file("two.py", "TWO = 2\n", "feat: two")
        draft2 = fx.write_draft(b2, tip2, "feat: two", "## Why\nNeeded.\n\n## What\n- Add two.py")

        _, rel2 = fx.ctl(
            [
                "release", "run", "--stack", stack, "--branch", b2,
                "--target", "main", "--approved-sha", tip2, "--draft-file", str(draft2),
            ],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(rel2["status"], "OK")
        self.assertFalse(rel2["is_draft"])

        create_calls = [argv for argv in fx.read_gh_log() if argv[:2] == ["pr", "create"]]
        self.assertEqual(len(create_calls), 2)
        self.assertNotIn("--draft", create_calls[1])

    # 8. Squash-merge restack with stale trunk worktree, rollback, and conflict auto-rollback
    def test_squash_merge_restack_with_stale_trunk_worktree_and_rollback(self) -> None:
        fx = self.fx
        stack = "replay-restack"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(
            ["stack", "init", "--stack", stack, "--trunk", "main", "--git-common-dir", fx.git_common_dir()],
            now=t0,
            expected_rc=0,
        )

        # Build 3-layer stack: layer-0 -> layer-1 -> layer-2
        fx.git(["checkout", "-b", "feat/layer-0", "main"])
        l0_sha = fx.commit_file("layer0.txt", "l0\n", "feat: layer 0")
        fx.git(["checkout", "-b", "feat/layer-1", "feat/layer-0"])
        l1_pre = fx.commit_file("layer1.txt", "l1\n", "feat: layer 1")
        l1_pid = fx.patch_id(l1_pre)
        fx.git(["checkout", "-b", "feat/layer-2", "feat/layer-1"])
        l2_pre = fx.commit_file("layer2.txt", "l2\n", "feat: layer 2")
        l2_pid = fx.patch_id(l2_pre)

        # Create secondary worktree holding local `main` behind origin/main
        stale_wt = fx.root / "stale-main-wt"
        fx.git(["worktree", "add", str(stale_wt), "main"])

        # Squash-merge layer-0 onto origin/main from a separate clone
        merger = fx.root / "merger"
        fx.git(["clone", str(fx.origin), str(merger)], cwd=fx.root)
        fx.git(["config", "user.name", "Merger"], cwd=merger)
        fx.git(["config", "user.email", "merger@example.com"], cwd=merger)
        fx.git(["config", "commit.gpgsign", "false"], cwd=merger)
        fx.commit_file("layer0.txt", "l0\n", "feat: layer 0 (#1)", cwd=merger)
        fx.git(["push", "origin", "main"], cwd=merger)

        # Restack layer-1 and layer-2 onto squash-merged origin/main
        _, rs = fx.ctl(
            [
                "restack", "run", "--stack", stack, "--trunk", "main",
                "--base-layer", "feat/layer-0", "--old-base-sha", l0_sha,
                "--squash-merged-onto-trunk",
                "--layer", "feat/layer-1", "--layer", "feat/layer-2",
            ],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(rs["status"], "OK")
        self.assertTrue(Path(rs["snapshot_path"]).is_file())
        l1_post = fx.rev_parse("refs/heads/feat/layer-1")
        l2_post = fx.rev_parse("refs/heads/feat/layer-2")
        self.assertNotEqual(l1_post, l1_pre)
        self.assertNotEqual(l2_post, l2_pre)
        self.assertEqual(fx.rev_parse("refs/heads/feat/layer-1^"), fx.rev_parse("origin/main"))
        self.assertEqual(fx.rev_parse("refs/heads/feat/layer-2^"), l1_post)
        self.assertEqual(fx.patch_id(l1_post), l1_pid)
        self.assertEqual(fx.patch_id(l2_post), l2_pid)

        # Rollback restores exact pre-restack SHAs
        _, rb = fx.ctl(["restack", "rollback", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(rb["status"], "ROLLED_BACK")
        self.assertEqual(fx.rev_parse("refs/heads/feat/layer-1"), l1_pre)
        self.assertEqual(fx.rev_parse("refs/heads/feat/layer-2"), l2_pre)

        # Conflicting squash-merge on origin/main triggers automatic rollback and clean tree
        fx.commit_file("layer1.txt", "conflicting upstream\n", "chore: conflict on main", cwd=merger)
        fx.git(["push", "origin", "main"], cwd=merger)

        rc_conf, conf = fx.ctl(
            [
                "restack", "run", "--stack", stack, "--trunk", "main",
                "--base-layer", "feat/layer-0", "--old-base-sha", l0_sha,
                "--squash-merged-onto-trunk",
                "--layer", "feat/layer-1", "--layer", "feat/layer-2",
            ],
            now=t0,
            expected_rc=3,
        )
        self.assertEqual(rc_conf, 3)
        self.assertEqual(conf["status"], "HALT")
        self.assertEqual(fx.rev_parse("refs/heads/feat/layer-1"), l1_pre)
        self.assertEqual(fx.rev_parse("refs/heads/feat/layer-2"), l2_pre)
        self.assertEqual(fx.git(["status", "--porcelain"]), "")

    # 9. Mechanical draft lint pass/fail and release gate HALT on invalid envelope
    def test_draft_lint_and_release_gate(self) -> None:
        fx = self.fx
        branch = "feat/draft-lint"
        t0 = "2026-04-01T10:00:00Z"

        fx.ctl(["branch", "create", "--branch", branch, "--trunk", "main"], now=t0, expected_rc=0)
        base_sha = fx.rev_parse("main")
        tip_sha = fx.commit_file("mod.py", "X = 1\n", "feat: add mod")

        handover = fx.state_root / branch / "handover.md"
        handover.parent.mkdir(parents=True, exist_ok=True)
        handover.write_text(
            "## Links\n- https://github.com/acme/repo/issues/42\n",
            encoding="utf-8",
        )

        # Valid draft passes
        valid_draft = fx.write_draft(
            branch,
            tip_sha,
            "feat: add mod",
            "## Why\nResolves https://github.com/acme/repo/issues/42.\n\n## What\n- Add `mod.py`",
        )
        _, ok_res = fx.ctl(
            [
                "draft", "lint", "--draft-file", str(valid_draft),
                "--approved-sha", tip_sha, "--handover-path", str(handover),
                "--base-sha", base_sha, "--tip-sha", tip_sha,
            ],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(ok_res["status"], "PASS")
        self.assertEqual(ok_res["failures"], [])

        # Violations: stale tip, H1 heading, placeholder section, PROCESS_VOCAB_RE, >12 bullets, missing link
        stale_sha = "0" * 40
        thirteen_bullets = "\n".join(f"- bullet {i}" for i in range(1, 14))
        bad_body = (
            "# Invalid H1\n"
            "This is unverified and has an open question.\n\n"
            "## Design\n"
            "N/A\n\n"
            f"## Changes\n{thirteen_bullets}"
        )
        bad_draft = fx.write_draft(branch, stale_sha, "feat: bad", bad_body)
        _, fail_res = fx.ctl(
            [
                "draft", "lint", "--draft-file", str(bad_draft),
                "--approved-sha", tip_sha, "--handover-path", str(handover),
                "--base-sha", base_sha, "--tip-sha", tip_sha,
            ],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(fail_res["status"], "FAIL")
        joined = "\n".join(fail_res["failures"])
        self.assertIn("Branch tip mismatch", joined)
        self.assertIn("uses H1 heading", joined)
        self.assertIn("placeholder-only section", joined)
        self.assertIn("Process vocabulary", joined)
        self.assertIn("cap 12", joined)
        self.assertIn("required URL missing", joined)

        # Release gate returns HALT (exit 3) on invalid draft envelope
        malformed = fx.state_root / branch / "malformed-draft.md"
        malformed.write_text("Not a valid envelope\n", encoding="utf-8")
        rc_rel, rel_halt = fx.ctl(
            [
                "release", "run", "--branch", branch, "--target", "main",
                "--approved-sha", tip_sha, "--draft-file", str(malformed),
            ],
            now=t0,
            expected_rc=3,
        )
        self.assertEqual(rc_rel, 3)
        self.assertEqual(rel_halt["status"], "HALT")
        self.assertEqual(rel_halt["reason"], "draft_invalid")

    # 10. Near-miss detection and false-positive immunity
    def test_near_miss_false_positive_immunity(self) -> None:
        fx = self.fx

        for opt_in_text in ("/orchestrate unattended\nDo work", "unattended\nDo work"):
            with self.subTest(case="opt_in", text=opt_in_text):
                _, res = fx.ctl(["near-miss", "--text", opt_in_text], expected_rc=0)
                self.assertEqual(res["status"], "opt_in")

        for near_miss_text in ("Run unatended please", "Run un-attended please"):
            with self.subTest(case="near_miss", text=near_miss_text):
                _, res = fx.ctl(["near-miss", "--text", near_miss_text], expected_rc=0)
                self.assertEqual(res["status"], "near_miss")

        for benign_word in (
            "attention",
            "attendee",
            "attended",
            "attending",
            "attendance",
            "attentive",
            "unattached",
            "unattainable",
            "unnatural",
        ):
            with self.subTest(case="benign", word=benign_word):
                _, res = fx.ctl(["near-miss", "--text", f"Please pay {benign_word} to this"], expected_rc=0)
                self.assertEqual(res["status"], "none")
                self.assertIsNone(res["escalation"])

        for esc_text, exp_unattended, exp_escalation in (
            ("/orchestrate stacked\nDo work", False, "stacked"),
            ("/orchestrate unattended full\nDo work", True, "full"),
            ("stacked\nDo work", False, "stacked"),
            ("unattended\nfull\nDo work", True, "full"),
        ):
            with self.subTest(case="escalation", text=esc_text):
                _, res = fx.ctl(["near-miss", "--text", esc_text], expected_rc=0)
                self.assertEqual(res["unattended"], exp_unattended)
                self.assertEqual(res["escalation"], exp_escalation)

        for prose_text in (
            "/orchestrate build a full stacked pipeline",
            "Implement full stacked support.\n\n## Answers\nfull\n",
        ):
            with self.subTest(case="escalation_prose", text=prose_text):
                _, res = fx.ctl(["near-miss", "--text", prose_text], expected_rc=0)
                self.assertEqual(res["status"], "none")
                self.assertIsNone(res["escalation"])

    # 11. Legacy v1 stack/state auto-migration end-to-end replay
    def test_legacy_v1_stack_and_state_auto_migration_replay(self) -> None:
        fx = self.fx
        stack = "replay-legacy-v1"
        branch = "feat/replay-legacy-v1"
        t0 = "2026-04-01T10:00:00Z"

        _, br = fx.ctl(["branch", "create", "--branch", branch, "--trunk", "main"], now=t0, expected_rc=0)
        base_sha = br["base_sha"]

        # Write legacy v1 stack.json (phase: ANALYSIS, no budgets) directly to disk
        stack_file = fx.state_root / "stacks" / stack / "stack.json"
        stack_file.parent.mkdir(parents=True, exist_ok=True)
        stack_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "stack_name": stack,
                    "trunk": "main",
                    "git_common_dir": fx.git_common_dir(),
                    "phase": "ANALYSIS",
                    "blocked": None,
                    "active_layer_index": 0,
                    "layers": [
                        {"index": 0, "branch": branch, "scope": "legacy", "pr": None, "status": "ACTIVE"}
                    ],
                    "updated_at": t0,
                }
            ),
            encoding="utf-8",
        )

        _, stk_read = fx.ctl(["stack", "read", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(stk_read["stack"]["phase"], "STACK_DECOMPOSITION")
        self.assertEqual(stk_read["stack"]["budgets"]["max_dispatches_per_layer"], 12)
        self.assertEqual(stk_read["stack"]["budgets"]["max_dispatches_per_run"], 30)
        self.assertEqual(stk_read["stack"]["budgets"]["max_wall_clock_minutes"], 90)

        # Write legacy state.json with pass="validate" directly to disk
        state_file = fx.state_root / branch / "state.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        legacy_validate = {
            "schema_version": 1,
            "git_anchor": {
                "repo": "work",
                "branch": branch,
                "target_branch": "main",
                "base_sha": base_sha,
                "branch_tip_sha": base_sha,
            },
            "lifecycle": {"phase": "IMPLEMENTING", "pass": "validate", "blocked_from": None},
            "gates": {"gate_1_plan_approved": True, "gate_2_release_approved": False},
            "retries": {"count": 0, "max_allowed": 3},
            "artifacts": {
                "plan_file": "plan.md",
                "handover_file": "handover.md",
                "roadblocks_file": "roadblocks.md",
                "last_verdict": None,
                "approved_sha": None,
            },
            "updated_at": t0,
        }
        state_file.write_text(json.dumps(legacy_validate), encoding="utf-8")

        _, drift_verify = fx.ctl(["boot", "drift", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(drift_verify["status"], "OK")
        self.assertEqual(drift_verify["resume_pass"], "verify")
        self.assertEqual(drift_verify["resume_step"], "A1-verify")

        _, st_mig = fx.ctl(["state", "migrate", "--branch", branch], now=t0, expected_rc=0)
        self.assertEqual(st_mig["state"]["lifecycle"]["pass"], "verify")
        self.assertEqual(json.loads(state_file.read_text(encoding="utf-8"))["lifecycle"]["pass"], "verify")

        # Write legacy state.json with pending_step="A2f" (no pass) and verify short -> A1f
        legacy_a2f = dict(legacy_validate)
        legacy_a2f["lifecycle"] = {"phase": "IMPLEMENTING", "blocked_from": None}
        legacy_a2f["pending_step"] = "A2f"
        state_file.write_text(json.dumps(legacy_a2f), encoding="utf-8")

        _, drift_short = fx.ctl(["boot", "drift", "--stack", stack], now=t0, expected_rc=0)
        self.assertEqual(drift_short["status"], "OK")
        self.assertEqual(drift_short["resume_pass"], "short")
        self.assertEqual(drift_short["resume_step"], "A1f")


class TestCtlNextRouterReplay(unittest.TestCase):
    """End-to-end CLI replay tests for `ctl.py next` + `ctl.py release run`."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.fx = ReplayFixture(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_e2e_unattended_fast_path_surfaces_non_blocking_and_releases_draft_pr(self) -> None:
        fx = self.fx
        t0 = "2026-06-01T00:00:00Z"

        # 1. Start unattended requirement -> pre-branch plan
        _, r1 = fx.ctl(
            ["next", "--requirement", "unattended\nAdd hello helper module."],
            now=t0,
            expected_rc=0,
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "plan")
        self.assertTrue(r1["unattended"])
        prov = Path(r1["provisional_path"])
        (prov / "plan.md").write_text("# Plan\n## Goal\nAdd hello.py.\n", encoding="utf-8")

        # 2. Plan completes -> creates branch, moves plan.md, auto-approves Gate 1 -> dispatches A1
        _, r2 = fx.ctl(
            [
                "next",
                "--provisional",
                str(prov),
                "--step",
                "plan",
                "--worker-reply",
                (
                    f"Report: {r1['report_path']}\n"
                    "Summary: Plan ready\n"
                    "Escalation: none\n"
                    "Branch: feat/hello-helper\n"
                    "Open items: 0\n"
                    "Result: READY"
                ),
            ],
            now="2026-06-01T00:01:00Z",
            expected_rc=0,
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "A1")
        stack = r2["stack_name"]
        branch = r2["branch"]
        self.assertEqual(branch, "feat/hello-helper")
        self.assertTrue((fx.state_root / branch / "plan.md").is_file())

        # 3. Worker commits + writes handover -> deterministic check passes -> dispatches B
        sha = fx.commit_file("hello.py", "def hello(): return 'world'\n", "feat: add hello")
        b_dir = fx.state_root / branch
        (b_dir / "handover.md").write_text(
            f"Branch tip: {sha}\n\n## Verification\n- python3 -m unittest: passed\n",
            encoding="utf-8",
        )
        _, r3 = fx.ctl(
            [
                "next",
                "--stack",
                stack,
                "--step",
                "A1",
                "--worker-reply",
                f"Report: {r2['report_path']}\nSummary: Implemented hello\nResult: DONE",
            ],
            now="2026-06-01T00:02:00Z",
            expected_rc=0,
        )
        self.assertEqual(r3["action"], "DISPATCH")
        self.assertEqual(r3["step_id"], "B")

        # 4. B APPROVE with Suggestion/Nitpick -> does NOT dispatch A1f; appends to handover & dispatches draft
        b_rep = Path(r3["report_path"])
        b_rep.parent.mkdir(parents=True, exist_ok=True)
        b_rep.write_text(
            "## Findings\n- Finding 1: Consider typing hello() return value.\n\n"
            "Finding 1: Nitpick New\n"
            "Item 1: defer Tier: small settled\n"
            "Open items: 0\nResult: APPROVE\n",
            encoding="utf-8",
        )
        _, r4 = fx.ctl(
            [
                "next",
                "--stack",
                stack,
                "--step",
                "B",
                "--report",
                str(b_rep),
                "--worker-reply",
                (
                    f"Report: {b_rep}\n"
                    "Summary: Approved with 1 nitpick\n"
                    "Finding 1: Nitpick New\n"
                    "Item 1: defer Tier: small settled\n"
                    "Open items: 0\n"
                    "Result: APPROVE"
                ),
            ],
            now="2026-06-01T00:03:00Z",
            expected_rc=0,
        )
        self.assertEqual(r4["action"], "DISPATCH")
        self.assertEqual(r4["step_id"], "draft")
        self.assertIn("review.md", r4["prompt"])
        self.assertIn("## Non-blocking review notes", (b_dir / "handover.md").read_text(encoding="utf-8"))

        # 5. draft completes -> unattended lint passes -> auto-approves Gate 2 -> emits RELEASE
        (b_dir / "pr-draft.md").write_text(
            f"Branch tip: {sha}\n"
            "Missing links: none\n"
            "Title: feat: add hello helper\n"
            "\n"
            "## Why\nProvide a reusable hello helper.\n\n"
            "## What\n- Add hello.py with hello().\n",
            encoding="utf-8",
        )
        _, r5 = fx.ctl(
            [
                "next",
                "--stack",
                stack,
                "--step",
                "draft",
                "--worker-reply",
                f"Report: {r4['report_path']}\nSummary: Draft ready\nResult: DONE",
            ],
            now="2026-06-01T00:04:00Z",
            expected_rc=0,
        )
        self.assertEqual(r5["action"], "RELEASE")
        self.assertIn("--unattended", r5["command"])
        # ctl.py next must NEVER invoke gh pr create
        gh_calls = [json.loads(line)["argv"] for line in fx.gh_log.read_text(encoding="utf-8").splitlines()] if fx.gh_log.exists() else []
        self.assertEqual([c for c in gh_calls if c[:2] == ["pr", "create"]], [])

        # 6. Execute ctl.py release run using the args from RELEASE payload
        rel_args = r5["release_args"]
        _, rel_out = fx.ctl(
            [
                "release",
                "run",
                "--branch",
                rel_args["branch"],
                "--target",
                rel_args["target"],
                "--approved-sha",
                rel_args["approved_sha"],
                "--draft-file",
                rel_args["draft_file"],
                "--trunk",
                rel_args["trunk"],
                "--stack",
                rel_args["stack"],
                "--unattended",
            ],
            now="2026-06-01T00:05:00Z",
            expected_rc=0,
        )
        self.assertEqual(rel_out["status"], "OK")
        self.assertTrue(rel_out["is_draft"])
        gh_calls = [json.loads(line)["argv"] for line in fx.gh_log.read_text(encoding="utf-8").splitlines()]
        pr_creates = [c for c in gh_calls if c[:2] == ["pr", "create"]]
        self.assertEqual(len(pr_creates), 1)
        self.assertIn("--draft", pr_creates[0])

        # 7. Feed release result back into ctl.py next -> DONE
        _, r6 = fx.ctl(
            ["next", "--stack", stack, "--release-result-json", json.dumps(rel_out)],
            now="2026-06-01T00:06:00Z",
            expected_rc=0,
        )
        self.assertEqual(r6["action"], "DONE")
        self.assertEqual(r6["reason"], "all_layers_released")

    def test_e2e_escalations_and_post_a1_halt_via_cli(self) -> None:
        fx = self.fx
        # multi-pr escalation -> decompose with zero extra branches
        _, r1 = fx.ctl(["next", "--requirement", "Multi-PR redesign"], now="2026-06-01T00:00:00Z", expected_rc=0)
        _, r2 = fx.ctl(
            [
                "next",
                "--provisional",
                r1["provisional_path"],
                "--step",
                "plan",
                "--worker-reply",
                f"Report: {r1['report_path']}\nSummary: Multi-PR\nEscalation: multi-pr\nOpen items: 0\nResult: READY",
            ],
            now="2026-06-01T00:01:00Z",
            expected_rc=0,
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "decompose")
        self.assertEqual(fx.git(["branch", "--format=%(refname:short)"]).splitlines(), ["main"])

        # Dirty worktree post-A1 returns exit code 3 (HALT)
        _, s1 = fx.ctl(["next", "--requirement", "unattended\nTiny fix"], now="2026-06-01T00:02:00Z", expected_rc=0)
        (Path(s1["provisional_path"]) / "plan.md").write_text("# Plan\n## Goal\nFix.\n", encoding="utf-8")
        _, s2 = fx.ctl(
            [
                "next",
                "--provisional",
                s1["provisional_path"],
                "--step",
                "plan",
                "--worker-reply",
                f"Report: {s1['report_path']}\nSummary: Ready\nEscalation: none\nBranch: fix/tiny\nOpen items: 0\nResult: READY",
            ],
            now="2026-06-01T00:03:00Z",
            expected_rc=0,
        )
        self.assertEqual(s2["step_id"], "A1")
        (fx.work / "stray.txt").write_text("dirty\n", encoding="utf-8")
        rc, halt_out = fx.ctl(
            [
                "next",
                "--stack",
                s2["stack_name"],
                "--step",
                "A1",
                "--worker-reply",
                f"Report: {s2['report_path']}\nSummary: Done\nResult: DONE",
            ],
            now="2026-06-01T00:04:00Z",
            expected_rc=3,
        )
        self.assertEqual(rc, 3)
        self.assertEqual(halt_out["action"], "HALT")

    def _make_main_checkout_dirty_and_behind(self) -> str:
        """Move origin/main ahead of a dirty main checkout; return the new trunk SHA."""
        fx = self.fx
        other = fx.root / "other"
        fx.git(["clone", str(fx.origin), str(other)], cwd=fx.root)
        fx.git(["config", "user.name", "Test Bot"], cwd=other)
        fx.git(["config", "user.email", "test@example.com"], cwd=other)
        fx.git(["config", "commit.gpgsign", "false"], cwd=other)
        latest = fx.commit_file("new.txt", "new\n", "feat: move trunk ahead", cwd=other)
        fx.git(["push", "origin", "main"], cwd=other)
        (fx.work / "README.md").write_text("# Uncommitted edit\n", encoding="utf-8")
        (Path(fx.git_common_dir()) / "info" / "exclude").write_text(".claude/worktrees/\n", encoding="utf-8")
        return latest

    def _main_checkout_state(self) -> tuple[str, str, str, str]:
        fx = self.fx
        return (
            fx.rev_parse("HEAD"),
            fx.git(["branch", "--show-current"]),
            fx.git(["status", "--porcelain"]),
            (fx.work / "README.md").read_text(encoding="utf-8"),
        )

    def test_follow_up_brief_starts_in_a_fresh_worktree(self) -> None:
        fx = self.fx
        outside = fx.root / "outside"
        outside.mkdir()
        latest = self._make_main_checkout_dirty_and_behind()
        before = self._main_checkout_state()
        brief = fx.state_root / "stacks" / ".start.brief1"
        brief.mkdir(parents=True)
        (brief / "requirements.md").write_text("Document the hello helper.\n", encoding="utf-8")

        worktree = fx.work / ".claude" / "worktrees" / "brief"
        fx.git(["fetch", "origin", "main"])
        fx.git(["worktree", "add", "--detach", str(worktree), "origin/main"])
        fx.git(["remote", "set-head", "origin", "main"])

        _, start = fx.ctl(
            ["next", "--provisional", str(brief)],
            now="2026-06-01T00:00:00Z",
            worktree=worktree,
            cwd=outside,
            expected_rc=0,
        )
        self.assertEqual(start["step_id"], "plan")
        self.assertIn(f"Work only in {worktree}", start["prompt"])
        (brief / "plan.md").write_text("# Plan\n## Goal\nDocument hello.\n", encoding="utf-8")

        _, gate = fx.ctl(
            [
                "next",
                "--provisional",
                str(brief),
                "--step",
                "plan",
                "--worker-reply",
                f"Report: {start['report_path']}\nSummary: Plan ready\nEscalation: none\n"
                "Branch: docs/follow-up\nOpen items: 0\nResult: READY",
            ],
            now="2026-06-01T00:01:00Z",
            worktree=worktree,
            cwd=outside,
            expected_rc=0,
        )
        self.assertEqual(gate["phase"], "WAITING_PLAN_APPROVAL")
        self.assertEqual(fx.git(["branch", "--show-current"], cwd=worktree), "docs/follow-up")
        self.assertEqual(fx.rev_parse("HEAD", cwd=worktree), latest)
        self.assertEqual(self._main_checkout_state(), before)

    def test_run_from_outside_the_repo_leaves_the_main_checkout_unchanged(self) -> None:
        fx = self.fx
        outside = fx.root / "outside"
        outside.mkdir()
        latest = self._make_main_checkout_dirty_and_behind()
        before = self._main_checkout_state()
        self.assertNotEqual(before[0], latest)

        worktree = fx.work / ".claude" / "worktrees" / "hello"
        fx.git(["fetch", "origin", "main"])
        fx.git(["worktree", "add", "--detach", str(worktree), "origin/main"])
        record = f"{worktree}\ncreated\n"

        def ctl(args: list[str], minute: int) -> dict[str, Any]:
            _, payload = fx.ctl(
                args, now=f"2026-06-01T00:0{minute}:00Z", worktree=worktree, cwd=outside, expected_rc=0
            )
            return payload

        start = ctl(["next", "--trunk", "main", "--requirement", "Add hello helper module."], 0)
        self.assertEqual(start["step_id"], "plan")
        self.assertIn(f"Work only in {worktree}", start["prompt"])
        prov = Path(start["provisional_path"])
        (prov / "worktree.txt").write_text(record, encoding="utf-8")
        (prov / "plan.md").write_text("# Plan\n## Goal\nAdd hello.py.\n", encoding="utf-8")

        gate = ctl(
            [
                "next",
                "--provisional",
                str(prov),
                "--step",
                "plan",
                "--worker-reply",
                f"Report: {start['report_path']}\nSummary: Plan ready\nEscalation: none\n"
                "Branch: feat/hello-helper\nOpen items: 0\nResult: READY",
            ],
            1,
        )
        self.assertEqual(gate["phase"], "WAITING_PLAN_APPROVAL")
        stack = gate["stack_name"]
        self.assertEqual(fx.git(["branch", "--show-current"], cwd=worktree), "feat/hello-helper")
        self.assertEqual(fx.rev_parse("HEAD", cwd=worktree), latest)
        self.assertEqual(
            (fx.state_root / "stacks" / stack / "worktree.txt").read_text(encoding="utf-8"), record
        )

        approved = ctl(["next", "--stack", stack, "--human-reply", "approve"], 2)
        self.assertEqual(approved["step_id"], "A1")
        self.assertIn(f"Work only in {worktree}, on branch feat/hello-helper.", approved["prompt"])

        archived = ctl(["archive", "--stack", stack], 3)
        self.assertEqual(
            (Path(archived["archive_dir"]) / "stack" / "worktree.txt").read_text(encoding="utf-8"), record
        )
        self.assertEqual(self._main_checkout_state(), before)


if __name__ == "__main__":
    unittest.main()
