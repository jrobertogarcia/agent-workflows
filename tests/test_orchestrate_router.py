"""Unit tests for skills/orchestrate/scripts/router.py (`ctl.py next`)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "skills" / "orchestrate" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from paths import branch_dir, stack_dir  # noqa: E402
from router import next_step  # noqa: E402
from state import load_stack, load_state, new_stack, new_state, save_stack, save_state  # noqa: E402


def _run_git(cwd: Path, args: list[str]) -> str:
    res = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")
    return res.stdout.strip()


class _MiniGitRepo:
    """Minimal bare origin + working clone for router unit tests."""

    def __init__(self, tmp: Path) -> None:
        self.root = tmp
        self.origin = tmp / "origin.git"
        self.work = tmp / "work"
        self.state = tmp / "state"
        self.state.mkdir(parents=True)
        _run_git(tmp, ["init", "--bare", "-b", "main", str(self.origin)])
        _run_git(tmp, ["clone", str(self.origin), str(self.work)])
        _run_git(self.work, ["config", "user.name", "Bot"])
        _run_git(self.work, ["config", "user.email", "bot@example.com"])
        _run_git(self.work, ["config", "commit.gpgsign", "false"])
        (self.work / "README.md").write_text("# Repo\n", encoding="utf-8")
        _run_git(self.work, ["add", "README.md"])
        _run_git(self.work, ["commit", "-m", "chore: init"])
        _run_git(self.work, ["push", "-u", "origin", "main"])

    def head(self) -> str:
        return _run_git(self.work, ["rev-parse", "HEAD"])

    def branches(self) -> list[str]:
        out = _run_git(self.work, ["branch", "--format=%(refname:short)"])
        return [b.strip() for b in out.splitlines() if b.strip()]

    def commit(self, rel: str, content: str, msg: str) -> str:
        p = self.work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        _run_git(self.work, ["add", rel])
        _run_git(self.work, ["commit", "-m", msg])
        return self.head()


def _valid_handover(sha: str, *, not_run: str | None = None) -> str:
    extra = f"\nNot run: {not_run}\n" if not_run else ""
    return f"Branch tip: {sha}\n\n## Verification\n- python3 -m unittest: 10 passed\n{extra}"


def _valid_pr_draft(sha: str) -> str:
    return (
        f"Branch tip: {sha}\n"
        "Missing links: none\n"
        "Title: feat: add feature\n"
        "\n"
        "## Why\nAdd the requested feature.\n\n"
        "## What\n- Implement the core change.\n"
    )


class TestPreBranchAndEscalation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = _MiniGitRepo(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fast_path_pre_branch_plan_to_done(self) -> None:
        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="Add a small greeting helper.",
            now="2026-01-01T00:00:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "plan")
        self.assertTrue(r1["pre_branch"])
        prov = Path(r1["provisional_path"])
        (prov / "plan.md").write_text("# Plan\n## Goal\nAdd greeting.\n", encoding="utf-8")
        self.assertEqual(self.repo.branches(), ["main"])

        # Plan completes with Escalation: none -> creates branch, moves plan.md, pauses at Gate 1
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=prov,
            step="plan",
            worker_reply=(
                f"Report: {r1['report_path']}\n"
                "Summary: Plan ready\n"
                "Escalation: none\n"
                "Branch: feat/greeting-helper\n"
                "Open items: 0\n"
                "Result: READY"
            ),
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r2["action"], "ASK_HUMAN")
        self.assertEqual(r2["touchpoint"], "Gate 1")
        self.assertEqual(r2["branch"], "feat/greeting-helper")
        stack_name = r2["stack_name"]
        self.assertIn("feat/greeting-helper", self.repo.branches())
        self.assertTrue((branch_dir(self.repo.state, "feat/greeting-helper") / "plan.md").is_file())

        # Approve Gate 1 -> dispatches A1
        r3 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            human_reply="approve",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r3["action"], "DISPATCH")
        self.assertEqual(r3["step_id"], "A1")

        # Worker commits and writes handover.md -> post-A1 passes -> dispatches B
        sha = self.repo.commit("greet.py", "def greet(): return 'hi'\n", "feat: add greet")
        b_dir = branch_dir(self.repo.state, "feat/greeting-helper")
        (b_dir / "handover.md").write_text(_valid_handover(sha), encoding="utf-8")
        r4 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            step="A1",
            worker_reply=f"Report: {r3['report_path']}\nSummary: Implemented greet\nResult: DONE",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r4["action"], "DISPATCH")
        self.assertEqual(r4["step_id"], "B")

        # B approves with a Suggestion -> appends to handover, passes review.md to draft
        b_report = Path(r4["report_path"])
        b_report.parent.mkdir(parents=True, exist_ok=True)
        b_report.write_text(
            "## Findings\n- Finding 1: Add docstring to greet.\n\n"
            "Finding 1: Suggestion New\n"
            "Item 1: defer Tier: small settled\n"
            "Open items: 0\nResult: APPROVE\n",
            encoding="utf-8",
        )
        r5 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            step="B",
            report_path=b_report,
            worker_reply=(
                f"Report: {b_report}\n"
                "Summary: Clean with 1 suggestion\n"
                "Finding 1: Suggestion New\n"
                "Item 1: defer Tier: small settled\n"
                "Open items: 0\n"
                "Result: APPROVE"
            ),
            now="2026-01-01T00:04:00Z",
        )
        self.assertEqual(r5["action"], "DISPATCH")
        self.assertEqual(r5["step_id"], "draft")
        self.assertIn("review.md", r5["prompt"])
        self.assertIn("## Non-blocking review notes", (b_dir / "handover.md").read_text(encoding="utf-8"))

        # draft completes -> Gate 2 ASK_HUMAN
        (b_dir / "pr-draft.md").write_text(_valid_pr_draft(sha), encoding="utf-8")
        r6 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            step="draft",
            worker_reply=f"Report: {r5['report_path']}\nSummary: Draft ready\nResult: DONE",
            now="2026-01-01T00:05:00Z",
        )
        self.assertEqual(r6["action"], "ASK_HUMAN")
        self.assertEqual(r6["touchpoint"], "Gate 2")

        # Approve Gate 2 -> emits RELEASE (never pushes directly)
        r7 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            human_reply="approve",
            now="2026-01-01T00:06:00Z",
        )
        self.assertEqual(r7["action"], "RELEASE")
        self.assertIn("release", r7["command"])
        self.assertIn("--attended", r7["command"])

        # Ingest release result -> DONE & RELEASED
        r8 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            release_result={"status": "OK", "pr_number": 42, "url": "https://example.com/pull/42"},
            now="2026-01-01T00:07:00Z",
        )
        self.assertEqual(r8["action"], "DONE")
        st = load_state(self.repo.state, "feat/greeting-helper")
        self.assertEqual(st["lifecycle"]["phase"], "RELEASED")
        stk = load_stack(self.repo.state, stack_name)
        self.assertEqual(stk["layers"][0]["pr"], 42)
        self.assertEqual(stk["layers"][0]["status"], "RELEASED")

    def test_escalations_create_zero_throwaway_branches(self) -> None:
        # multi-pr escalation from plan -> decompose
        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="Big multi-part refactor",
            now="2026-01-01T00:00:00Z",
        )
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=r1["provisional_path"],
            step="plan",
            worker_reply=(
                f"Report: {r1['report_path']}\n"
                "Summary: Needs multiple PRs\n"
                "Escalation: multi-pr\n"
                "Open items: 0\n"
                "Result: READY"
            ),
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "decompose")
        self.assertEqual(self.repo.branches(), ["main"])

        # high-ambiguity escalation from plan -> story
        r3 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="Vague product idea",
            now="2026-01-01T00:02:00Z",
        )
        r4 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=r3["provisional_path"],
            step="plan",
            worker_reply=(
                f"Report: {r3['report_path']}\n"
                "Summary: Too ambiguous\n"
                "Escalation: high-ambiguity\n"
                "Open items: 2\n"
                "Result: READY"
            ),
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r4["action"], "DISPATCH")
        self.assertEqual(r4["step_id"], "story")
        self.assertEqual(self.repo.branches(), ["main"])

    def test_opt_ins_and_near_miss_and_abandon(self) -> None:
        # stacked opt-in skips plan & story -> decompose
        r_stack = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="/orchestrate stacked\nSplit auth and billing",
            now="2026-01-01T00:00:00Z",
        )
        self.assertEqual(r_stack["action"], "DISPATCH")
        self.assertEqual(r_stack["step_id"], "decompose")

        # full opt-in skips pre-branch plan -> story
        r_full = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="/orchestrate full\nComplex workflow",
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r_full["action"], "DISPATCH")
        self.assertEqual(r_full["step_id"], "story")

        # near-miss asks confirmation; yes -> unattended
        r_nm = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="unatended\nAdd helper",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r_nm["action"], "ASK_HUMAN")
        r_yes = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=r_nm["provisional_path"],
            human_reply="yes",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r_yes["action"], "DISPATCH")
        self.assertTrue(r_yes["unattended"])

        # abandon removes provisional dir
        prov = Path(r_yes["provisional_path"])
        r_ab = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=prov,
            human_reply="abandon",
            now="2026-01-01T00:04:00Z",
        )
        self.assertEqual(r_ab["action"], "DONE")
        self.assertFalse(prov.exists())

    def test_invalid_proposed_branch_asks_human(self) -> None:
        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="Small fix",
            now="2026-01-01T00:00:00Z",
        )
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=r1["provisional_path"],
            step="plan",
            worker_reply=(
                f"Report: {r1['report_path']}\n"
                "Summary: Ready\n"
                "Escalation: none\n"
                "Branch: main\n"
                "Open items: 0\n"
                "Result: READY"
            ),
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r2["action"], "ASK_HUMAN")
        self.assertEqual(r2["touchpoint"], "Branch")


class TestActiveLayerChecksAndReview(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = _MiniGitRepo(Path(self._tmp.name))
        self.branch = "feat/core-change"
        _run_git(self.repo.work, ["switch", "-c", self.branch])
        self.base_sha = self.repo.head()
        self.stack_name = "core-change"
        save_stack(
            self.repo.state,
            self.stack_name,
            new_stack(
                self.stack_name,
                "main",
                phase="LAYERS",
                unattended=True,
                layers=[{"index": 0, "branch": self.branch, "scope": "", "pr": None, "status": "ACTIVE"}],
                active_layer_index=0,
                now="2026-01-01T00:00:00Z",
            ),
            now="2026-01-01T00:00:00Z",
        )
        (stack_dir(self.repo.state, self.stack_name) / "requirements.md").write_text(
            "unattended\nCore change\n", encoding="utf-8"
        )
        b_dir = branch_dir(self.repo.state, self.branch)
        b_dir.mkdir(parents=True, exist_ok=True)
        (b_dir / "plan.md").write_text("# Plan\n## Goal\nCore change.\n", encoding="utf-8")
        st = new_state(
            "work",
            self.branch,
            "main",
            self.base_sha,
            self.base_sha,
            phase="IMPLEMENTING",
            pass_name="plan",
            max_retries=2,
            now="2026-01-01T00:00:00Z",
        )
        st["gates"]["gate_1_plan_approved"] = True
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:00:00Z")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_post_a1_dirty_tree_halts_without_phase_mutation(self) -> None:
        (self.repo.work / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
        r = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="A1",
            worker_reply="Report: /tmp/r.md\nSummary: Done\nResult: DONE",
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r["status"], "HALT")
        self.assertEqual(r["action"], "HALT")
        self.assertEqual(load_state(self.repo.state, self.branch)["lifecycle"]["phase"], "IMPLEMENTING")

    def test_post_a1_missing_handover_triggers_a1_fix_then_blocks_at_cap(self) -> None:
        self.repo.commit("a.py", "x = 1\n", "feat: add a")
        # Retry 1 -> A1-fix
        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="A1",
            worker_reply="Report: /tmp/r.md\nSummary: Done\nResult: DONE",
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "A1-fix")
        self.assertTrue((branch_dir(self.repo.state, self.branch) / "fix-input.md").is_file())

        # Retry 2 (hits max_retries=2) -> BLOCKED
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="A1-fix",
            worker_reply="Report: /tmp/r2.md\nSummary: Done\nResult: DONE",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r2["action"], "BLOCKED")
        self.assertEqual(r2["reason"], "retry_cap_reached")

    def test_post_a1_unattended_not_run_blocks(self) -> None:
        sha = self.repo.commit("a.py", "x = 1\n", "feat: add a")
        (branch_dir(self.repo.state, self.branch) / "handover.md").write_text(
            _valid_handover(sha, not_run="integration suite — changes review or rollout: yes"),
            encoding="utf-8",
        )
        r = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="A1",
            worker_reply="Report: /tmp/r.md\nSummary: Done\nResult: DONE",
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r["action"], "BLOCKED")
        self.assertEqual(r["reason"], "unattended_not_run")

    def test_b_request_changes_selects_only_blocking_findings(self) -> None:
        sha = self.repo.commit("a.py", "x = 1\n", "feat: add a")
        b_dir = branch_dir(self.repo.state, self.branch)
        (b_dir / "handover.md").write_text(_valid_handover(sha), encoding="utf-8")
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "AUDITING"
        st["git_anchor"]["branch_tip_sha"] = sha
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:01:00Z")

        r = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="B",
            worker_reply=(
                "Report: /tmp/b.md\n"
                "Summary: 1 important bug and 1 nitpick\n"
                "Finding 1: Important New\n"
                "Finding 2: Nitpick New\n"
                "Item 1: fix Tier: small settled\n"
                "Item 2: defer Tier: small settled\n"
                "Open items: 0\n"
                "Result: REQUEST CHANGES"
            ),
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r["action"], "DISPATCH")
        self.assertEqual(r["step_id"], "A1f")
        fix_text = (b_dir / "fix-input.md").read_text(encoding="utf-8")
        self.assertIn("Selected: 1", fix_text)
        self.assertNotIn("Selected: 1, 2", fix_text)

    def test_b_request_changes_large_leaves_for_gate_2(self) -> None:
        sha = self.repo.commit("a.py", "x = 1\n", "feat: add a")
        b_dir = branch_dir(self.repo.state, self.branch)
        (b_dir / "handover.md").write_text(_valid_handover(sha), encoding="utf-8")
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "AUDITING"
        st["git_anchor"]["branch_tip_sha"] = sha
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:01:00Z")

        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="B",
            worker_reply=(
                "Report: /tmp/b.md\n"
                "Summary: Needs architectural rethink\n"
                "Finding 1: Critical New\n"
                "Item 1: discuss Tier: large needs-you\n"
                "Open items: 1\n"
                "Result: REQUEST CHANGES"
            ),
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "draft")
        (b_dir / "pr-draft.md").write_text(_valid_pr_draft(sha), encoding="utf-8")
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="draft",
            worker_reply="Report: /tmp/d.md\nSummary: Drafted\nResult: DONE",
            now="2026-01-01T00:03:00Z",
        )
        # Even in unattended mode, REQUEST CHANGES stops at Gate 2
        self.assertEqual(r2["action"], "ASK_HUMAN")
        self.assertEqual(r2["touchpoint"], "Gate 2")

    def test_unattended_draft_lint_redraft_then_stops_at_gate_2(self) -> None:
        sha = self.repo.commit("a.py", "x = 1\n", "feat: add a")
        b_dir = branch_dir(self.repo.state, self.branch)
        (b_dir / "handover.md").write_text(_valid_handover(sha), encoding="utf-8")
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "WAITING_RELEASE_APPROVAL"
        st["git_anchor"]["branch_tip_sha"] = sha
        st["artifacts"]["approved_sha"] = sha
        st["artifacts"]["last_verdict"] = "APPROVE"
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:01:00Z")

        # Write a draft with process vocabulary ("unverified")
        bad_draft = _valid_pr_draft(sha).replace("requested feature", "unverified feature")
        (b_dir / "pr-draft.md").write_text(bad_draft, encoding="utf-8")

        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="draft",
            worker_reply="Report: /tmp/d.md\nSummary: Draft\nResult: DONE",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "draft")

        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="draft",
            worker_reply="Report: /tmp/d.md\nSummary: Draft\nResult: DONE",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r2["action"], "ASK_HUMAN")
        self.assertEqual(r2["touchpoint"], "Gate 2")
        self.assertFalse(r2["unattended"])


class TestBudgetsBlockedCommentsAndCloseOut(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = _MiniGitRepo(Path(self._tmp.name))
        self.branch = "feat/demo"
        _run_git(self.repo.work, ["switch", "-c", self.branch])
        self.base_sha = self.repo.head()
        self.stack_name = "demo"
        save_stack(
            self.repo.state,
            self.stack_name,
            new_stack(
                self.stack_name,
                "main",
                phase="LAYERS",
                unattended=True,
                layers=[{"index": 0, "branch": self.branch, "scope": "", "pr": 10, "status": "ACTIVE"}],
                active_layer_index=0,
                now="2026-01-01T00:00:00Z",
            ),
            now="2026-01-01T00:00:00Z",
        )
        (stack_dir(self.repo.state, self.stack_name) / "requirements.md").write_text("Demo\n", encoding="utf-8")
        b_dir = branch_dir(self.repo.state, self.branch)
        b_dir.mkdir(parents=True, exist_ok=True)
        (b_dir / "plan.md").write_text("# Plan\n## Goal\nDemo.\n", encoding="utf-8")
        (b_dir / "handover.md").write_text(_valid_handover(self.base_sha), encoding="utf-8")
        st = new_state(
            "work",
            self.branch,
            "main",
            self.base_sha,
            self.base_sha,
            phase="IMPLEMENTING",
            pass_name="verify",
            now="2026-01-01T00:00:00Z",
        )
        st["gates"]["gate_1_plan_approved"] = True
        st["lifecycle"]["phase"] = "BLOCKED"
        st["lifecycle"]["blocked_from"] = "IMPLEMENTING"
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:00:00Z")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_blocked_retry_maps_legacy_a2_and_a2f_and_resets_budget(self) -> None:
        b_dir = branch_dir(self.repo.state, self.branch)
        stk = load_stack(self.repo.state, self.stack_name)
        stk["budgets"]["dispatches_in_run"] = 30
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")
        (b_dir / "roadblocks.md").write_text(
            "2026-01-01T00:00:00Z A2 budget_exceeded: max_dispatches_per_run\n",
            encoding="utf-8",
        )
        r = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="retry",
            now="2026-01-01T00:05:00Z",
        )
        self.assertEqual(r["action"], "DISPATCH")
        self.assertEqual(r["step_id"], "A1-verify")
        self.assertEqual(load_stack(self.repo.state, self.stack_name)["budgets"]["dispatches_in_run"], 1)

        # Also check A2f -> A1f
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "BLOCKED"
        st["lifecycle"]["blocked_from"] = "IMPLEMENTING"
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:06:00Z")
        (b_dir / "roadblocks.md").write_text("2026-01-01T00:06:00Z A2f failed\n", encoding="utf-8")
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="retry",
            now="2026-01-01T00:07:00Z",
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "A1f")

    def test_blocked_adopt_dispatches_a1_verify(self) -> None:
        r = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="adopt",
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r["action"], "DISPATCH")
        self.assertEqual(r["step_id"], "A1-verify")

    def test_close_out_inventory_resolve_validation_and_archive(self) -> None:
        stk = load_stack(self.repo.state, self.stack_name)
        stk["phase"] = "CLOSE_OUT"
        stk["active_layer_index"] = None
        stk["layers"][0]["status"] = "RELEASED"
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")

        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "inventory")

        inv_report = Path(r1["report_path"])
        inv_report.parent.mkdir(parents=True, exist_ok=True)
        inv_report.write_text("## Links\n\n## C1\nC1: ticket — review — file follow-up\n", encoding="utf-8")
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="inventory",
            report_path=inv_report,
            worker_reply=f"Report: {inv_report}\nSummary: 1 item\nOpen items: 1\nResult: READY",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "resolve")
        self.assertEqual(r2["purpose"], "close-out")

        r3 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="resolve",
            worker_reply="Report: /tmp/rc.md\nSummary: Settled\nInventory changes: 0\nResult: SETTLED",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r3["action"], "ASK_HUMAN")
        self.assertEqual(r3["touchpoint"], "Close-out")

        # Unknown C99 rejected without mutating phase
        r_bad = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="approve C99",
            now="2026-01-01T00:04:00Z",
        )
        self.assertEqual(r_bad["action"], "ASK_HUMAN")
        self.assertEqual(r_bad["unmatched_items"], ["C99"])
        self.assertEqual(load_stack(self.repo.state, self.stack_name)["phase"], "WAITING_CLOSE_OUT_APPROVAL")

        # Approve C1 -> dispatches tickets -> DONE archives
        r4 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="approve C1",
            now="2026-01-01T00:05:00Z",
        )
        self.assertEqual(r4["action"], "DISPATCH")
        self.assertEqual(r4["step_id"], "tickets")

        r5 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="tickets",
            worker_reply="Report: /tmp/t.md\nSummary: Done\nC1: written https://example.com/issues/1\nResult: DONE",
            now="2026-01-01T00:06:00Z",
        )
        self.assertEqual(r5["action"], "DONE")
        self.assertEqual(r5["reason"], "archived")
        self.assertFalse(stack_dir(self.repo.state, self.stack_name).exists())

    def test_budget_exceeded_transient_and_vacuous_resolve(self) -> None:
        # Budget breach before dispatch -> BLOCKED
        stk = load_stack(self.repo.state, self.stack_name)
        stk["budgets"]["dispatches_in_run"] = 30
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "IMPLEMENTING"
        st["lifecycle"]["blocked_from"] = None
        st["lifecycle"]["pass"] = "plan"
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:00:00Z")
        r_bud = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r_bud["action"], "BLOCKED")
        self.assertEqual(r_bud["reason"], "budget_exceeded")

        # Reset budgets, test 1st transient re-dispatches, 2nd transient sets BLOCKED
        stk["budgets"]["dispatches_in_run"] = 0
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:02:00Z")
        st["lifecycle"]["phase"] = "IMPLEMENTING"
        st["lifecycle"]["blocked_from"] = None
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:02:00Z")
        r_t1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="A1",
            worker_reply="Garbage without Result line",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r_t1["action"], "DISPATCH")
        self.assertEqual(r_t1["step_id"], "A1")
        r_t2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="A1",
            worker_reply="Still garbage",
            now="2026-01-01T00:04:00Z",
        )
        self.assertEqual(r_t2["action"], "BLOCKED")
        self.assertEqual(r_t2["reason"], "transient_retry_exhausted")

        # Vacuous resolve failure forces Gate 1 attended stop in unattended mode
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "PLANNING"
        st["lifecycle"]["blocked_from"] = None
        st["gates"]["gate_1_plan_approved"] = False
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:05:00Z")
        r_vac = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="resolve",
            worker_reply="Report: /tmp/res.md\nSummary: Cannot reach tracker\nResult: STOPPED",
            now="2026-01-01T00:06:00Z",
        )
        self.assertEqual(r_vac["action"], "ASK_HUMAN")
        self.assertEqual(r_vac["touchpoint"], "Gate 1")
        self.assertEqual(r_vac["stop_reason"], "vacuous_resolve_failure")

    def test_comments_reopen_triage_adopt_replies_to_released(self) -> None:
        stk = load_stack(self.repo.state, self.stack_name)
        stk["layers"][0]["status"] = "RELEASED"
        stk["active_layer_index"] = None
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "RELEASED"
        st["lifecycle"]["blocked_from"] = None
        st["gates"]["gate_2_release_approved"] = True
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:00:00Z")

        def stub_gh(args: list[str], cwd: Any) -> subprocess.CompletedProcess[str]:
            query = args[-1]
            if "reviewThreads" in query:
                payload = {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": [
                                        {
                                            "isResolved": False,
                                            "isOutdated": False,
                                            "path": "README.md",
                                            "line": 1,
                                            "originalLine": 1,
                                            "comments": {
                                                "pageInfo": {"hasNextPage": False},
                                                "nodes": [
                                                    {
                                                        "author": {"login": "reviewer"},
                                                        "body": "Please clarify README",
                                                        "url": "https://example.com/c/1",
                                                    }
                                                ],
                                            },
                                        }
                                    ],
                                }
                            }
                        }
                    }
                }
            elif "reviews(" in query:
                payload = {"data": {"repository": {"pullRequest": {"reviews": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}}}}}
            else:
                payload = {"data": {"repository": {"pullRequest": {"author": {"login": "me"}, "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}}}}}
            return subprocess.CompletedProcess(args=["gh", *args], returncode=0, stdout=json.dumps(payload), stderr="")

        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="reopen",
            gh_runner=stub_gh,
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "resolve")
        self.assertEqual(r1["purpose"], "triage")

        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="resolve",
            worker_reply="Report: /tmp/t.md\nSummary: Triaged\nItem 1: defer Tier: small settled\nResult: SETTLED",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r2["action"], "ASK_HUMAN")
        self.assertEqual(r2["touchpoint"], "Triage")

        r3 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="adopt",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r3["action"], "DISPATCH")
        self.assertEqual(r3["step_id"], "replies")

        r4 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="replies",
            worker_reply="Report: /tmp/rep.md\nSummary: Replies drafted\nResult: DONE",
            now="2026-01-01T00:04:00Z",
        )
        self.assertEqual(r4["action"], "DONE")
        self.assertEqual(load_state(self.repo.state, self.branch)["lifecycle"]["phase"], "RELEASED")

    def test_stacked_restack_upper_check_rollback_and_pass(self) -> None:
        # Create lower commit + upper branch on top
        lower_sha1 = self.repo.commit("lower.txt", "v1\n", "feat: lower v1")
        _run_git(self.repo.work, ["push", "-u", "origin", self.branch])
        upper_branch = "feat/upper"
        _run_git(self.repo.work, ["switch", "-c", upper_branch])
        upper_sha1 = self.repo.commit("upper.txt", "u1\n", "feat: upper v1")
        _run_git(self.repo.work, ["push", "-u", "origin", upper_branch])
        _run_git(self.repo.work, ["switch", self.branch])
        lower_sha2 = self.repo.commit("lower.txt", "v2\n", "fix: lower v2")

        stk = load_stack(self.repo.state, self.stack_name)
        stk["layers"] = [
            {"index": 0, "branch": self.branch, "scope": "lower", "pr": 10, "status": "ACTIVE"},
            {"index": 1, "branch": upper_branch, "scope": "upper", "pr": 11, "status": "RELEASED"},
        ]
        stk["active_layer_index"] = 0
        stk["unattended"] = False
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")

        b_dir = branch_dir(self.repo.state, self.branch)
        (b_dir / "pr-draft.md").write_text(_valid_pr_draft(lower_sha2), encoding="utf-8")
        st = load_state(self.repo.state, self.branch)
        st["git_anchor"]["base_sha"] = lower_sha1
        st["git_anchor"]["branch_tip_sha"] = lower_sha2
        st["lifecycle"]["phase"] = "WAITING_RELEASE_APPROVAL"
        st["lifecycle"]["blocked_from"] = None
        st["artifacts"]["approved_sha"] = lower_sha2
        st["artifacts"]["last_verdict"] = "APPROVE"
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:00:00Z")

        # Approve Gate 2 -> restacks upper and dispatches upper-check
        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="approve",
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "upper-check")
        self.assertNotEqual(_run_git(self.repo.work, ["rev-parse", upper_branch]), upper_sha1)

        # Failing upper-check rolls back refs and returns HALT
        r_fail = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="upper-check",
            worker_reply="Report: /tmp/uc.md\nSummary: Test broke\nResult: FAIL-IN-SCOPE",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r_fail["status"], "HALT")
        self.assertTrue(r_fail["rolled_back"])
        self.assertEqual(_run_git(self.repo.work, ["rev-parse", upper_branch]), upper_sha1)

        # Re-approve -> restack again -> PASS upper-check -> RELEASE with leases & upper_prs
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="approve",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "upper-check")

        r_pass = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            step="upper-check",
            worker_reply="Report: /tmp/uc2.md\nSummary: Clean\nResult: PASS",
            now="2026-01-01T00:04:00Z",
        )
        self.assertEqual(r_pass["action"], "RELEASE")
        self.assertIn("--leases-json", r_pass["command"])
        self.assertIn("--upper-prs-json", r_pass["command"])


if __name__ == "__main__":
    unittest.main()
