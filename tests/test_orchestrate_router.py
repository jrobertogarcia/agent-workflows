"""Unit tests for skills/orchestrate/scripts/router.py (`ctl.py next`)."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "skills" / "orchestrate" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ctl  # noqa: E402
from boot import locate  # noqa: E402
from paths import branch_dir, stack_dir  # noqa: E402
from router import next_step  # noqa: E402
from state import load_stack, load_state, new_stack, new_state, save_stack, save_state  # noqa: E402
from watch import enable, scan  # noqa: E402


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


def _inventory(*kinds: str) -> str:
    return "".join(f"## C{n}\nC{n}: {kind} — source — action\n\n" for n, kind in enumerate(kinds, 1))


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
        self.assertNotIn("--unmerged-pr", r7["command"])
        self.assertNotIn("--parent-pr", r7["command"])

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

    def test_stack_decomposition_invalid_branch_narrow_appends_feedback(self) -> None:
        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="stacked\n\nTwo-layer change",
            now="2026-01-01T00:00:00Z",
        )
        self.assertEqual(r1["action"], "DISPATCH")
        self.assertEqual(r1["step_id"], "decompose")
        stack_name = r1["stack_name"]

        # Propose an invalid branch name -> stays in STACK_DECOMPOSITION and asks human
        dec_report = Path(r1["report_path"])
        dec_report.parent.mkdir(parents=True, exist_ok=True)
        dec_report.write_text("Branch: feat/bad..name\nScope: invalid layer\n", encoding="utf-8")
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            step="decompose",
            report_path=dec_report,
            worker_reply=(
                f"Report: {dec_report}\n"
                "Summary: Proposed layers\n"
                "Layers: 1\n"
                "Result: READY"
            ),
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r2["action"], "ASK_HUMAN")
        self.assertEqual(r2["phase"], "STACK_DECOMPOSITION")

        # Reply `narrow <direction>` -> appends feedback to requirements.md and re-dispatches decompose
        r3 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=stack_name,
            human_reply="narrow use valid kebab-case branches",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r3["action"], "DISPATCH")
        self.assertEqual(r3["step_id"], "decompose")
        req_text = (stack_dir(self.repo.state, stack_name) / "requirements.md").read_text(encoding="utf-8")
        self.assertIn("use valid kebab-case branches", req_text)

    def test_pre_branch_resume_after_escalation_and_resolve_transient_retry(self) -> None:
        # 1. Escalate plan -> story, then `attend` (and crash resume) stays on story instead of restarting plan
        r1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="unattended\n\nAmbiguous feature",
            now="2026-01-01T00:00:00Z",
        )
        prov = r1["provisional_path"]
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=prov,
            step="plan",
            worker_reply=(
                f"Report: {r1['report_path']}\n"
                "Summary: Needs story review\n"
                "Escalation: high-ambiguity\n"
                "Branch: none\n"
                "Open items: 0\n"
                "Result: READY"
            ),
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "story")

        r_attend = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=prov,
            human_reply="attend",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r_attend["action"], "DISPATCH")
        self.assertEqual(r_attend["step_id"], "story")
        self.assertFalse(r_attend["unattended"])

        # 2. Pre-branch plan with open items -> resolve -> transient retry preserves source & plan inputs
        r_p1 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            requirement="Small feature with question",
            now="2026-01-01T00:10:00Z",
        )
        prov2 = Path(r_p1["provisional_path"])
        (prov2 / "plan.md").write_text("# Plan\n## Goal\nDemo.\n", encoding="utf-8")
        r_p2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=prov2,
            step="plan",
            worker_reply=(
                f"Report: {r_p1['report_path']}\n"
                "Summary: Ready with 1 question\n"
                "Escalation: none\n"
                "Branch: feat/with-question\n"
                "Open items: 1\n"
                "Result: READY"
            ),
            now="2026-01-01T00:11:00Z",
        )
        self.assertEqual(r_p2["action"], "DISPATCH")
        self.assertEqual(r_p2["step_id"], "resolve")
        self.assertEqual(r_p2["purpose"], "plan")

        r_retry = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            provisional_path=prov2,
            step="resolve",
            worker_reply="malformed transient output",
            now="2026-01-01T00:12:00Z",
        )
        self.assertEqual(r_retry["action"], "DISPATCH")
        self.assertEqual(r_retry["step_id"], "resolve")
        self.assertEqual(r_retry["purpose"], "plan")
        self.assertIn(str(prov2 / "plan.md"), r_retry["prompt"])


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

        # Subsequent resume/poll without human_reply must stay at Gate 2, not auto-approve
        r3 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            now="2026-01-01T00:04:00Z",
        )
        self.assertEqual(r3["action"], "ASK_HUMAN")
        self.assertEqual(r3["touchpoint"], "Gate 2")
        self.assertFalse(r3["unattended"])

        # Explicit human approval clears the lint-stopped marker and proceeds to RELEASE
        r4 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="approve",
            now="2026-01-01T00:05:00Z",
        )
        self.assertEqual(r4["action"], "RELEASE")
        self.assertFalse((b_dir / ".draft-lint-stopped").exists())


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

    def _close_out(self, now: str = "2026-01-01T01:00:00Z", **kwargs: Any) -> dict[str, Any]:
        return next_step(
            self.repo.state, worktree=self.repo.work, repo_root=ROOT, stack_name=self.stack_name, now=now, **kwargs
        )

    def _close_out_stack(self, phase: str, inventory: str | None = None, **budgets: Any) -> Path:
        stk = load_stack(self.repo.state, self.stack_name)
        stk["phase"] = phase
        stk["active_layer_index"] = None
        stk["layers"][0]["status"] = "RELEASED"
        stk["budgets"].update(budgets)
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")
        s_dir = stack_dir(self.repo.state, self.stack_name)
        if inventory is not None:
            (s_dir / "inventory.md").write_text(inventory, encoding="utf-8")
        return s_dir

    def _assert_waiting(self, action: dict[str, Any]) -> None:
        self.assertEqual(action["action"], "ASK_HUMAN")
        self.assertEqual(action["touchpoint"], "Close-out")
        self.assertEqual(action["verbs"], ["approve", "approve <C1...>", "skip", "abandon"])
        self.assertEqual(load_stack(self.repo.state, self.stack_name)["phase"], "WAITING_CLOSE_OUT_APPROVAL")

    def test_close_out_bare_approve_waits_for_ticket_and_branch_items(self) -> None:
        kinds = ("ticket-edit", "draft", "leave", "ticket-new", "repo-edit", "branch")
        inventory = "## Links\n\n" + _inventory(*kinds)
        for follow_up in ("approve C4", "skip"):
            with self.subTest(follow_up=follow_up):
                self._close_out_stack("WAITING_CLOSE_OUT_APPROVAL", inventory)
                r = self._close_out(human_reply=" Approve ")
                self._assert_waiting(r)
                self.assertEqual(r["accepted_items"], ["C2", "C5"])
                self.assertEqual(r["remaining_items"], ["C1", "C4", "C6"])
                self.assertIn("Nothing was written", r["message"])

                r2 = self._close_out(human_reply=follow_up)
                if follow_up == "skip":
                    self.assertEqual(r2["action"], "DONE")
                    self.assertFalse(stack_dir(self.repo.state, self.stack_name).exists())
                else:
                    self.assertEqual(r2["step_id"], "tickets")
                    self.assertIn("C4", r2["prompt"])
                    self.assertNotIn("C1", r2["prompt"])

    def test_close_out_bare_approve_finishes_without_ticket_or_branch_items(self) -> None:
        self._close_out_stack("WAITING_CLOSE_OUT_APPROVAL", _inventory("draft", "repo-edit", "leave"))
        r = self._close_out(human_reply="approve")
        self.assertEqual(r["action"], "DONE")
        self.assertEqual(r["accepted_items"], ["C1", "C2"])
        self.assertTrue(Path(r["inventory_path"]).is_file())
        self.assertFalse(stack_dir(self.repo.state, self.stack_name).exists())

    def test_close_out_ambiguous_approvals_change_nothing(self) -> None:
        self._close_out_stack("WAITING_CLOSE_OUT_APPROVAL", _inventory("draft"))
        for reply in ("approve all", "approve looks good", "approve c1", "looks good"):
            with self.subTest(reply=reply):
                self._assert_waiting(self._close_out(human_reply=reply))

    def test_close_out_items_with_unclear_kind_need_explicit_approval(self) -> None:
        nested = "Text:\n````\n```\ncode\n```\n```\n````\n\n"
        cases = {
            "unknown kind": (_inventory("mystery"), ["C1"]),
            "no kind line": ("## C1\nDestination: -\n", ["C1"]),
            "two kinds": ("## C1\nC1: draft or ticket-new — source — action\n", ["C1"]),
            "contradictory duplicate": (_inventory("ticket-new") + "## C1\nC1: leave — quoted — none\n", ["C1"]),
            "after nested fence": (_inventory("draft") + nested + "## C2\nC2: ticket-new — source — action\n", ["C2"]),
            "after unclosed fence": (_inventory("draft") + "```\n\n## C2\nC2: ticket-new — s — a\n", ["C2"]),
        }
        for name, (inventory, remaining) in cases.items():
            with self.subTest(case=name):
                self._close_out_stack("WAITING_CLOSE_OUT_APPROVAL", inventory)
                r = self._close_out(human_reply="approve")
                self._assert_waiting(r)
                self.assertEqual(r["remaining_items"], remaining)

    def test_close_out_bare_approve_never_archives_unreadable_inventory(self) -> None:
        for inventory in (None, "## Links\n\nnone\n"):
            with self.subTest(inventory=inventory):
                self._close_out_stack("WAITING_CLOSE_OUT_APPROVAL", inventory)
                r = self._close_out(human_reply="approve")
                self._assert_waiting(r)
                self.assertEqual(r["inventory_path"] is None, inventory is None)

    def test_close_out_budget_restarts_for_preparation_and_ticket_writes(self) -> None:
        spent = {"run_started_at": "2026-01-01T00:00:00Z", "dispatches_in_run": 30}
        self._close_out_stack("CLOSE_OUT", **spent)
        r = self._close_out(now="2026-01-03T00:00:00Z")
        self.assertEqual((r["action"], r.get("step_id")), ("DISPATCH", "inventory"))

        self._close_out_stack("WAITING_CLOSE_OUT_APPROVAL", _inventory("ticket-new", "ticket-new"), **spent)
        r = self._close_out(now="2026-01-05T00:00:00Z", human_reply="approve C2")
        self.assertEqual((r["action"], r.get("step_id")), ("DISPATCH", "tickets"))
        self.assertIn("C2", r["prompt"])

    def test_close_out_resolve_stays_within_the_session_budget(self) -> None:
        self._close_out_stack("CLOSE_OUT", dispatches_in_run=30)
        r = self._close_out(
            step="inventory", worker_reply="Report: /tmp/i.md\nSummary: 1 item\nOpen items: 1\nResult: READY"
        )
        self.assertEqual((r["action"], r["reason"]), ("BLOCKED", "budget_exceeded"))

    def test_close_out_page_is_replaced_and_returned(self) -> None:
        s_dir = self._close_out_stack("CLOSE_OUT")
        page = s_dir / "close-out.md"
        page.write_text("stale\n", encoding="utf-8")
        r = self._close_out(
            step="inventory", worker_reply="Report: /tmp/i.md\nSummary: 1 item\nOpen items: 1\nResult: READY"
        )
        self.assertEqual(r["step_id"], "resolve")
        self.assertIn(str(page), r["prompt"])
        self.assertFalse(page.exists())

        r = self._close_out(
            step="resolve", worker_reply="Report: /tmp/r.md\nSummary: ok\nInventory changes: 0\nResult: SETTLED"
        )
        self._assert_waiting(r)
        self.assertIsNone(r["page_path"])
        self.assertIn(str(s_dir / "inventory.md"), r["message"])

        page.write_text("page\n", encoding="utf-8")
        r = self._close_out()
        self.assertEqual(r["page_path"], str(page))
        self.assertIn(str(page), r["message"])

        r = self._close_out(step="tickets", worker_reply="Report: /tmp/t.md\nSummary: no access\nResult: STOPPED")
        self._assert_waiting(r)
        self.assertEqual((r["inventory_path"], r["page_path"]), (str(s_dir / "inventory.md"), str(page)))

    def _scan(self) -> list[dict[str, Any]]:
        merged = json.dumps({"state": "MERGED", "url": "https://example.com/10", "closedAt": "2026-01-02T00:00:00Z"})
        return scan(
            self.repo.root, gh_runner=lambda args, cwd: subprocess.CompletedProcess(args, 0, merged, "")
        )["ready"]

    def _prepare_from_scan(self, **kwargs: Any) -> dict[str, Any]:
        """Start close-out from a scan, with the checkout dirty and on another run's active branch."""
        enable(self.repo.root, now="2026-01-01T00:00:00Z")
        self._close_out_stack("LAYERS")
        stk = load_stack(self.repo.state, self.stack_name)
        stk["git_common_dir"] = str(self.repo.work / ".git")
        save_stack(self.repo.state, self.stack_name, stk)
        other = [{"index": 0, "branch": "feat/other", "scope": "", "pr": None, "status": "ACTIVE"}]
        save_stack(
            self.repo.state, "other", new_stack("other", "main", phase="LAYERS", layers=other, active_layer_index=0)
        )
        _run_git(self.repo.work, ["switch", "-C", "feat/other"])
        (self.repo.work / "README.md").write_text("uncommitted\n", encoding="utf-8")

        (run,) = self._scan()
        return next_step(
            run["state_root"],
            worktree=run["worktree"],
            repo_root=ROOT,
            stack_name=run["stack_name"],
            pr_states=run["pr_states"],
            now="2026-01-03T00:00:00Z",
            **kwargs,
        )

    def test_watch_prepares_a_run_once(self) -> None:
        self.assertEqual(self._prepare_from_scan()["detail"]["status"], "AMBIGUOUS")

        r = self._prepare_from_scan(branch="")
        self.assertEqual((r["action"], r.get("step_id")), ("DISPATCH", "inventory"))
        self.assertEqual(len(self._scan()), 1, "an interrupted preparation is picked up again")

        r = self._close_out(
            branch="",
            step="inventory",
            worker_reply="Report: /tmp/i.md\nSummary: 1 item\nOpen items: 1\nResult: READY",
        )
        self.assertEqual(r["step_id"], "resolve")
        r = self._close_out(
            branch="",
            step="resolve",
            worker_reply="Report: /tmp/r.md\nSummary: ok\nInventory changes: 0\nResult: SETTLED",
        )
        self._assert_waiting(r)
        self.assertEqual(self._scan(), [])
        self.assertEqual((self.repo.work / "README.md").read_text(encoding="utf-8"), "uncommitted\n")

    def test_close_out_reply_works_from_another_runs_branch(self) -> None:
        self._prepare_from_scan(branch="")
        self._close_out_stack("WAITING_CLOSE_OUT_APPROVAL", _inventory("ticket-new", "ticket-new"))
        reply = f"{self.stack_name} approve C2"
        loc = locate(self.repo.state, message=reply, worktree=self.repo.work)
        self.assertEqual(loc["reason"], "stack_branch_conflict")

        loc = locate(self.repo.state, message=reply, current_branch="", worktree=self.repo.work)
        self.assertEqual((loc["status"], loc["remainder"]), ("LOCATED", "approve C2"))
        r = self._close_out(branch="", human_reply=loc["remainder"])
        self.assertEqual((r["action"], r.get("step_id")), ("DISPATCH", "tickets"))
        self.assertIn("C2", r["prompt"])

    def test_watch_does_not_repeat_failed_or_empty_preparations(self) -> None:
        cases = {
            "Report: /tmp/i.md\nSummary: no access\nResult: STOPPED": "BLOCKED",
            "Report: /tmp/i.md\nSummary: none\nOpen items: 0\nResult: READY": "DONE",
        }
        for reply, action in cases.items():
            with self.subTest(action=action):
                self._prepare_from_scan(branch="")
                r = self._close_out(branch="", step="inventory", worker_reply=reply)
                self.assertEqual(r["action"], action)
                self.assertEqual(self._scan(), [])
                if action == "BLOCKED":
                    stk = load_stack(self.repo.state, self.stack_name)
                    stk["blocked"] = None
                    save_stack(self.repo.state, self.stack_name, stk)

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

    def test_blocked_retry_preserves_plan_and_draft_steps(self) -> None:
        b_dir = branch_dir(self.repo.state, self.branch)

        # 1. Blocked from PLANNING (before Gate 1) -> retry dispatches plan without setting gate_1
        st = load_state(self.repo.state, self.branch)
        st["lifecycle"]["phase"] = "BLOCKED"
        st["lifecycle"]["blocked_from"] = "PLANNING"
        st["gates"]["gate_1_plan_approved"] = False
        save_state(self.repo.state, self.branch, st, now="2026-01-01T00:00:00Z")
        (b_dir / "roadblocks.md").write_text(
            "2026-01-01T00:00:00Z plan worker_stopped\n", encoding="utf-8"
        )
        r_plan = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="retry",
            now="2026-01-01T00:01:00Z",
        )
        self.assertEqual(r_plan["action"], "DISPATCH")
        self.assertEqual(r_plan["step_id"], "plan")
        st_after_plan = load_state(self.repo.state, self.branch)
        self.assertEqual(st_after_plan["lifecycle"]["phase"], "PLANNING")
        self.assertFalse(st_after_plan["gates"]["gate_1_plan_approved"])

        # 2. Blocked from WAITING_RELEASE_APPROVAL (draft) -> retry dispatches draft
        st2 = load_state(self.repo.state, self.branch)
        st2["lifecycle"]["phase"] = "BLOCKED"
        st2["lifecycle"]["blocked_from"] = "WAITING_RELEASE_APPROVAL"
        st2["gates"]["gate_1_plan_approved"] = True
        save_state(self.repo.state, self.branch, st2, now="2026-01-01T00:02:00Z")
        (b_dir / "roadblocks.md").write_text(
            "2026-01-01T00:02:00Z draft worker_stopped\n", encoding="utf-8"
        )
        r_draft = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            human_reply="retry",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r_draft["action"], "DISPATCH")
        self.assertEqual(r_draft["step_id"], "draft")
        self.assertEqual(load_state(self.repo.state, self.branch)["lifecycle"]["phase"], "WAITING_RELEASE_APPROVAL")

    def test_multi_upper_layer_restack_out_of_order_replies(self) -> None:
        lower_sha1 = self.repo.commit("lower.txt", "v1\n", "feat: lower v1")
        _run_git(self.repo.work, ["push", "-u", "origin", self.branch])
        upper1 = "feat/upper-1"
        _run_git(self.repo.work, ["switch", "-c", upper1])
        self.repo.commit("u1.txt", "u1\n", "feat: upper 1")
        _run_git(self.repo.work, ["push", "-u", "origin", upper1])
        upper2 = "feat/upper-2"
        _run_git(self.repo.work, ["switch", "-c", upper2])
        self.repo.commit("u2.txt", "u2\n", "feat: upper 2")
        _run_git(self.repo.work, ["push", "-u", "origin", upper2])
        _run_git(self.repo.work, ["switch", self.branch])
        lower_sha2 = self.repo.commit("lower.txt", "v2\n", "fix: lower v2")

        stk = load_stack(self.repo.state, self.stack_name)
        stk["layers"] = [
            {"index": 0, "branch": self.branch, "scope": "lower", "pr": 10, "status": "ACTIVE"},
            {"index": 1, "branch": upper1, "scope": "upper1", "pr": 11, "status": "RELEASED"},
            {"index": 2, "branch": upper2, "scope": "upper2", "pr": 12, "status": "RELEASED"},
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

        # Approve Gate 2 -> sequential dispatch for upper1 without parallel_dispatches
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
        self.assertEqual(r1["branch"], upper1)
        self.assertNotIn("parallel_dispatches", r1)

        # Out-of-order reply for upper2 -> removes upper2 and dispatches remaining upper1
        r2 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            branch=upper2,
            step="upper-check",
            worker_reply="Report: /tmp/uc2.md\nSummary: Clean\nResult: PASS",
            now="2026-01-01T00:02:00Z",
        )
        self.assertEqual(r2["action"], "DISPATCH")
        self.assertEqual(r2["step_id"], "upper-check")
        self.assertEqual(r2["branch"], upper1)

        # Reply for upper1 -> proceeds to RELEASE with both upper PRs
        r3 = next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            branch=upper1,
            step="upper-check",
            worker_reply="Report: /tmp/uc1.md\nSummary: Clean\nResult: PASS",
            now="2026-01-01T00:03:00Z",
        )
        self.assertEqual(r3["action"], "RELEASE")
        self.assertEqual(r3["release_args"]["upper_prs"], {upper1: 11, upper2: 12})

    def test_activate_layer_passes_has_merged_lower_for_merged_predecessor(self) -> None:
        stk = load_stack(self.repo.state, self.stack_name)
        stk["layers"] = [
            {"index": 0, "branch": self.branch, "scope": "lower", "pr": 10, "status": "RELEASED"},
            {"index": 1, "branch": "feat/open-mid", "scope": "mid", "pr": 11, "status": "RELEASED"},
            {"index": 2, "branch": "feat/next-layer", "scope": "upper", "pr": None, "status": "PENDING"},
        ]
        stk["active_layer_index"] = None
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")

        captured: dict[str, Any] = {}

        def _fake_create_branch(*args: Any, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {
                "status": "OK",
                "target_branch": "feat/open-mid",
                "base_sha": self.base_sha,
                "branch_tip_sha": self.base_sha,
            }

        with mock.patch("router.create_branch", side_effect=_fake_create_branch):
            res = next_step(
                self.repo.state,
                worktree=self.repo.work,
                repo_root=ROOT,
                stack_name=self.stack_name,
                pr_states={10: {"state": "MERGED"}, 11: {"state": "OPEN"}},
                now="2026-01-01T00:01:00Z",
            )
        self.assertEqual(res["action"], "DISPATCH")
        self.assertEqual(res["step_id"], "plan")
        self.assertTrue(captured.get("has_merged_lower"))
        self.assertEqual(captured.get("open_layers"), ["feat/open-mid"])
        self.assertEqual(captured.get("parent"), "feat/open-mid")

    def _set_up_stacked_release(self, layers: list[tuple[str, int | None, str]]) -> str:
        """Create one commit and branch per (branch, pr, status) layer; the ACTIVE one awaits release approval."""
        _run_git(self.repo.work, ["switch", "main"])
        tips: list[str] = []
        for i, (branch, _, _) in enumerate(layers):
            _run_git(self.repo.work, ["switch", "-c", branch])
            tips.append(self.repo.commit(f"l{i}.txt", "v1\n", f"feat: layer {i}"))
            if layers[i][2] == "RELEASED":
                _run_git(self.repo.work, ["push", "-u", "origin", branch])
        active = next(i for i, lyr in enumerate(layers) if lyr[2] == "ACTIVE")
        branch, tip = layers[active][0], tips[active]
        _run_git(self.repo.work, ["switch", branch])

        stk = load_stack(self.repo.state, self.stack_name)
        stk["layers"] = [
            {"index": i, "branch": name, "scope": "", "pr": pr, "status": status}
            for i, (name, pr, status) in enumerate(layers)
        ]
        stk["active_layer_index"] = active
        stk["unattended"] = False
        save_stack(self.repo.state, self.stack_name, stk, now="2026-01-01T00:00:00Z")

        b_dir = branch_dir(self.repo.state, branch)
        b_dir.mkdir(parents=True, exist_ok=True)
        (b_dir / "pr-draft.md").write_text(_valid_pr_draft(tip), encoding="utf-8")
        st = new_state(
            "work",
            branch,
            layers[active - 1][0],
            tips[active - 1],
            tip,
            phase="WAITING_RELEASE_APPROVAL",
            now="2026-01-01T00:00:00Z",
        )
        st["artifacts"]["approved_sha"] = tip
        st["artifacts"]["last_verdict"] = "APPROVE"
        save_state(self.repo.state, branch, st, now="2026-01-01T00:00:00Z")
        return tip

    def _next(self, **kwargs: Any) -> dict[str, Any]:
        return next_step(
            self.repo.state,
            worktree=self.repo.work,
            repo_root=ROOT,
            stack_name=self.stack_name,
            now="2026-01-01T00:01:00Z",
            **kwargs,
        )

    def _stack_flags(self, action: dict[str, Any]) -> list[str]:
        self.assertEqual(action["action"], "RELEASE", action)
        cmd = action["command"]
        self.assertIn("--target-is-layer", cmd)
        return [
            arg
            for flag, value in zip(cmd, cmd[1:])
            if flag in ("--unmerged-pr", "--parent-pr")
            for arg in (flag, value)
        ]

    def test_two_pr_release_links_stack_from_router_command(self) -> None:
        tip = self._set_up_stacked_release([("feat/l0", 10, "RELEASED"), ("feat/l1", None, "ACTIVE")])
        action = self._next(human_reply="approve", pr_states={10: {"state": "OPEN"}})
        self.assertEqual(self._stack_flags(action), ["--unmerged-pr", "10", "--parent-pr", "10"])

        calls: list[list[str]] = []

        def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            seen = [c[:2] for c in calls]
            rc, out = 0, ""
            if args[:2] == ["pr", "view"]:
                if ["pr", "create"] in seen:
                    out = json.dumps(
                        {
                            "number": 11,
                            "state": "OPEN",
                            "baseRefName": "feat/l0",
                            "headRefOid": tip,
                            "isDraft": False,
                            "url": "https://github.com/org/repo/pull/11",
                        }
                    )
                else:
                    rc = 1
            elif args[0] == "api":
                linked = ["stack", "link"] in seen
                out = json.dumps([{"number": 12, "pull_requests": [{"number": 10}, {"number": 11}]}] if linked else [])
            return subprocess.CompletedProcess(args, rc, out, "")

        stdout = io.StringIO()
        with mock.patch("git_pr.default_gh_runner", fake_gh), contextlib.redirect_stdout(stdout):
            ctl.main(action["command"][2:])
        self.assertEqual(json.loads(stdout.getvalue())["status"], "OK", stdout.getvalue())
        self.assertEqual(
            [c for c in calls if c[0] == "stack"], [["stack", "link", "--base", "main", "10", "11"]]
        )

    def test_stacked_release_excludes_merged_bottom_pr(self) -> None:
        self._set_up_stacked_release(
            [("feat/l0", 10, "RELEASED"), ("feat/l1", 11, "RELEASED"), ("feat/l2", None, "ACTIVE")]
        )
        action = self._next(
            human_reply="approve", pr_states={10: {"state": "MERGED"}, 11: {"state": "OPEN"}}
        )
        self.assertEqual(self._stack_flags(action), ["--unmerged-pr", "11", "--parent-pr", "11"])

    def test_stacked_rerelease_through_upper_check_passes_prs_bottom_to_top(self) -> None:
        self._set_up_stacked_release(
            [
                ("feat/l0", 9, "RELEASED"),
                ("feat/l1", 10, "RELEASED"),
                ("feat/l2", 11, "ACTIVE"),
                ("feat/l3", 12, "RELEASED"),
            ]
        )
        pr_states = {9: {"state": "MERGED"}, 10: {"state": "OPEN"}, 12: {"state": "OPEN"}}
        check = self._next(human_reply="approve", pr_states=pr_states)
        self.assertEqual(check.get("step_id"), "upper-check", check)
        action = self._next(
            step="upper-check",
            worker_reply="Report: /tmp/uc.md\nSummary: Clean\nResult: PASS",
            pr_states=pr_states,
        )
        self.assertEqual(
            self._stack_flags(action),
            ["--unmerged-pr", "10", "--unmerged-pr", "11", "--unmerged-pr", "12", "--parent-pr", "10"],
        )

    def test_stacked_release_omits_flags_when_parent_merged(self) -> None:
        self._set_up_stacked_release([("feat/l0", 10, "RELEASED"), ("feat/l1", None, "ACTIVE")])
        action = self._next(human_reply="approve", pr_states={10: {"state": "MERGED"}})
        self.assertEqual(self._stack_flags(action), [])

    def test_stacked_release_omits_flags_when_lower_pr_missing(self) -> None:
        self._set_up_stacked_release(
            [("feat/l0", None, "RELEASED"), ("feat/l1", 11, "RELEASED"), ("feat/l2", None, "ACTIVE")]
        )
        action = self._next(human_reply="approve", pr_states={11: {"state": "OPEN"}})
        self.assertEqual(self._stack_flags(action), [])


if __name__ == "__main__":
    unittest.main()
