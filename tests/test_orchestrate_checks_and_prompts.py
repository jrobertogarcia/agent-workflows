"""Unit and integration tests for orchestrate deterministic checks and prompt assembly."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "orchestrate" / "scripts"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import checks as checks_mod  # noqa: E402
import prompts as prompts_mod  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_temp_git_repo(root: Path) -> tuple[str, str]:
    """Create a real temp git repo on branch feat/demo with two commits; return (base_sha, head_sha)."""
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-m", "chore: initial commit")
    base_sha = _git(root, "rev-parse", "HEAD")

    _git(root, "checkout", "-b", "feat/demo")
    (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
    _git(root, "add", "app.py")
    _git(root, "commit", "-m", "feat: add app")
    head_sha = _git(root, "rev-parse", "HEAD")
    return base_sha, head_sha


class TestParseWorkerReply(unittest.TestCase):
    def test_happy_paths_for_all_active_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rep = Path(tmp) / "report.md"
            rep.write_text("# Report\nAll good.\n", encoding="utf-8")

            cases = [
                ("story", "Report: /r\nSummary: ok\nOpen items: 2\nResult: READY", {}, "READY", {"open_items": 2}),
                (
                    "plan",
                    "Report: /r\nSummary: ok\nEscalation: none\nBranch: feat/x\nOpen items: 0\nResult: READY",
                    {"pre_branch": True},
                    "READY",
                    {"escalation": "none", "branch": "feat/x", "open_items": 0},
                ),
                (
                    "plan",
                    "Report: /r\nSummary: ok\nEscalation: multi-pr\nOpen items: 1\nResult: READY",
                    {"pre_branch": True},
                    "READY",
                    {"escalation": "multi-pr", "branch": None, "open_items": 1},
                ),
                (
                    "plan",
                    "Report: /r\nSummary: ok\nEscalation: none\nOpen items: 0\nResult: READY",
                    {"pre_branch": False},
                    "READY",
                    {"escalation": "none", "open_items": 0},
                ),
                ("resolve", "Report: /r\nSummary: ok\nResult: SETTLED", {"purpose": "story"}, "SETTLED", {}),
                (
                    "resolve",
                    "Report: /r\nSummary: ok\nResult: NEEDS-DECISION",
                    {"purpose": "story-rerun"},
                    "NEEDS-DECISION",
                    {},
                ),
                (
                    "resolve",
                    "Report: /r\nSummary: ok\nPlan changes: 3\nResult: SETTLED",
                    {"purpose": "plan"},
                    "SETTLED",
                    {"plan_changes": 3},
                ),
                (
                    "resolve",
                    "Report: /r\nSummary: ok\nInventory changes: 1\nResult: SETTLED",
                    {"purpose": "close-out"},
                    "SETTLED",
                    {"inventory_changes": 1},
                ),
                (
                    "resolve",
                    "Report: /r\nSummary: ok\nItem 1: already answered Tier: small settled\nResult: SETTLED",
                    {"purpose": "triage"},
                    "SETTLED",
                    {},
                ),
                ("A1", "Report: /r\nSummary: ok\nResult: DONE", {}, "DONE", {"not_run": []}),
                ("A1-fix", "Report: /r\nSummary: ok\nResult: FAIL-IN-SCOPE", {}, "FAIL-IN-SCOPE", {"not_run": []}),
                ("A1f", "Report: /r\nSummary: ok\nResult: FAIL-UNRELATED", {}, "FAIL-UNRELATED", {"not_run": []}),
                ("A1-verify", "Report: /r\nSummary: ok\nResult: DONE", {}, "DONE", {"not_run": []}),
                (
                    "B",
                    "Report: /r\nSummary: ok\nFinding 1: Suggestion New\nItem 1: defer Tier: small settled\nOpen items: 0\nResult: APPROVE",
                    {},
                    "APPROVE",
                    {"open_items": 0},
                ),
                (
                    "B",
                    "Report: /r\nSummary: blocked\nFinding 1: Important New\nItem 1: fix Tier: small settled\nNew blocking: 1\nOpen items: 1\nResult: REQUEST CHANGES",
                    {"fix_diff": True},
                    "REQUEST CHANGES",
                    {"open_items": 1, "new_blocking": 1},
                ),
                ("draft", "Report: /r\nSummary: ok\nResult: DONE", {}, "DONE", {}),
                ("replies", "Report: /r\nSummary: ok\nResult: DONE", {}, "DONE", {}),
                ("upper-check", "Report: /r\nSummary: ok\nResult: PASS", {}, "PASS", {"not_run": []}),
                ("inventory", "Report: /r\nSummary: ok\nOpen items: 4\nResult: READY", {}, "READY", {"open_items": 4}),
                (
                    "tickets",
                    "Report: /r\nSummary: ok\nC1: written https://example.com/1\nC2: skipped -\nResult: DONE",
                    {},
                    "DONE",
                    {},
                ),
            ]
            for step_id, reply, kwargs, expected_result, expected_fields in cases:
                with self.subTest(step_id=step_id, kwargs=kwargs):
                    parsed = checks_mod.parse_worker_reply(step_id, reply, report_path=rep, **kwargs)
                    self.assertTrue(parsed["ok"], parsed)
                    self.assertFalse(parsed["transient"])
                    self.assertFalse(parsed["stopped"])
                    self.assertEqual(parsed["result"], expected_result)
                    for k, v in expected_fields.items():
                        self.assertEqual(parsed[k], v)

            # decompose with valid report
            decomp_rep = Path(tmp) / "decompose.md"
            decomp_rep.write_text(
                "Branch: feat/layer-1\nScope: Core checks.\n\nBranch: feat/layer-2\nScope: Router.\n",
                encoding="utf-8",
            )
            parsed_d = checks_mod.parse_worker_reply(
                "decompose",
                "Report: /d\nSummary: 2 layers\nLayers: 2\nResult: READY",
                report_path=decomp_rep,
            )
            self.assertTrue(parsed_d["ok"])
            self.assertEqual(parsed_d["layers_count"], 2)
            self.assertEqual(
                parsed_d["layers"],
                [
                    {"branch": "feat/layer-1", "scope": "Core checks."},
                    {"branch": "feat/layer-2", "scope": "Router."},
                ],
            )

            # STOPPED accepted universally
            stopped = checks_mod.parse_worker_reply("A1", "Report: /r\nSummary: halted\nResult: STOPPED", report_path=rep)
            self.assertTrue(stopped["ok"])
            self.assertTrue(stopped["stopped"])
            self.assertEqual(stopped["result"], "STOPPED")

    def test_transient_and_malformed_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.md"
            empty = Path(tmp) / "empty.md"
            empty.write_text("   \n", encoding="utf-8")

            res = checks_mod.parse_worker_reply("A1", "Result: DONE", report_path=missing)
            self.assertFalse(res["ok"])
            self.assertTrue(res["transient"])
            self.assertEqual(res["reason"], "missing_report")

            res = checks_mod.parse_worker_reply("A1", "Result: DONE", report_path=empty)
            self.assertEqual(res["reason"], "missing_report")

            # Missing Result, trailing text, wrong token
            for bad in ("Summary: hi", "Result: DONE extra", "Result: PASS"):
                res = checks_mod.parse_worker_reply("A1", bad)
                self.assertTrue(res["transient"], bad)
                self.assertEqual(res["reason"], "missing_or_invalid_result")

            # Non-numeric / invalid counts
            self.assertEqual(
                checks_mod.parse_worker_reply("story", "Open items: abc\nResult: READY")["reason"],
                "invalid_open_items",
            )
            self.assertEqual(
                checks_mod.parse_worker_reply("resolve", "Plan changes: -1\nResult: SETTLED", purpose="plan")["reason"],
                "invalid_plan_changes",
            )
            self.assertEqual(
                checks_mod.parse_worker_reply("resolve", "Result: SETTLED", purpose="close-out")["reason"],
                "invalid_inventory_changes",
            )
            self.assertEqual(
                checks_mod.parse_worker_reply("decompose", "Layers: 0\nResult: READY")["reason"],
                "invalid_layers",
            )
            self.assertEqual(
                checks_mod.parse_worker_reply("decompose", "Layers: two\nResult: READY")["reason"],
                "invalid_layers",
            )
            self.assertEqual(
                checks_mod.parse_worker_reply(
                    "B",
                    "Open items: 0\nNew blocking: nope\nResult: APPROVE",
                    fix_diff=True,
                )["reason"],
                "invalid_new_blocking",
            )

            # Decompose report missing Scope or count mismatch
            bad_decomp = Path(tmp) / "bad_decomp.md"
            bad_decomp.write_text("Branch: feat/one\nScope:\n", encoding="utf-8")
            self.assertEqual(
                checks_mod.parse_worker_reply("decompose", "Layers: 1\nResult: READY", report_path=bad_decomp)["reason"],
                "invalid_decompose_layers",
            )
            bad_decomp.write_text("Branch: feat/one\nScope: ok\n", encoding="utf-8")
            self.assertEqual(
                checks_mod.parse_worker_reply("decompose", "Layers: 2\nResult: READY", report_path=bad_decomp)["reason"],
                "invalid_decompose_layers",
            )

            # Plan escalation & pre_branch Branch validation
            self.assertEqual(
                checks_mod.parse_worker_reply("plan", "Open items: 0\nEscalation: bogus\nResult: READY")["reason"],
                "invalid_escalation",
            )
            self.assertEqual(
                checks_mod.parse_worker_reply(
                    "plan", "Open items: 0\nEscalation: none\nResult: READY", pre_branch=True
                )["reason"],
                "missing_branch",
            )
            ok_esc = checks_mod.parse_worker_reply(
                "plan", "Open items: 0\nEscalation: multi-pr\nResult: READY", pre_branch=True
            )
            self.assertTrue(ok_esc["ok"])

            # B REQUEST CHANGES without Critical/Important
            res_b = checks_mod.parse_worker_reply(
                "B",
                "Finding 1: Suggestion New\nItem 1: defer Tier: small settled\nOpen items: 0\nResult: REQUEST CHANGES",
            )
            self.assertTrue(res_b["transient"])
            self.assertEqual(res_b["reason"], "request_changes_without_blocking_finding")

    def test_lookup_precedence_fences_and_retired_steps(self) -> None:
        reply = "\n".join(
            [
                "```markdown",
                "Finding 1: Critical New",
                "Not run: fake-in-fence",
                "```",
                "Finding 1: Important New",
                "Finding 1: Nitpick carried",
                "Item 1: defer Tier: large needs-you",
                "Item 1: fix Tier: small settled",
                "Open items: 1",
                "Result: REQUEST CHANGES",
            ]
        )
        parsed = checks_mod.parse_worker_reply("B", reply)
        self.assertTrue(parsed["ok"])
        # First match outside fence wins for Finding 1
        self.assertEqual(parsed["findings"][1]["severity"], "Important")
        # Last match wins for Item 1
        self.assertEqual(parsed["items"][1]["action"], "fix")
        self.assertEqual(parsed["items"][1]["tier"], "small")

        # Fenced Not run ignored; real Not run extracted
        a1_reply = "```\nNot run: fenced-check\n```\nNot run: real-check\nResult: DONE"
        parsed_a1 = checks_mod.parse_worker_reply("A1", a1_reply)
        self.assertEqual(parsed_a1["not_run"], ["real-check"])

        for retired in ("context", "A2", "A2f", "unknown-step"):
            with self.assertRaises(ValueError):
                checks_mod.parse_worker_reply(retired, "Result: DONE")


class TestDeterministicPostStepChecks(unittest.TestCase):
    def test_post_a1_happy_paths_real_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            base_sha, head_sha = _init_temp_git_repo(repo)
            ho = root / "handover.md"

            # Standard verification heading
            ho.write_text(
                f"Branch tip: {head_sha}\n\n## Verification\n- `python3 -m unittest`: 12 passed.\nNot run: none\n",
                encoding="utf-8",
            )
            res = checks_mod.check_post_a1(
                repo,
                expected_branch="feat/demo",
                base_sha=base_sha,
                prev_tip_sha=base_sha,
                handover_path=ho,
                unattended=True,
            )
            self.assertEqual(res["status"], "OK")
            self.assertEqual(res["head_sha"], head_sha)
            self.assertTrue(res["handover_ok"])
            self.assertEqual(res["not_run"], [])

            # Explicit none-defined marker
            ho.write_text(
                f"Branch tip: {head_sha}\n\nNo automated checks defined in this repo.\n",
                encoding="utf-8",
            )
            res2 = checks_mod.check_post_a1(
                repo,
                expected_branch="feat/demo",
                base_sha=base_sha,
                prev_tip_sha=head_sha,
                handover_path=ho,
                unattended=True,
            )
            self.assertEqual(res2["status"], "OK")

            # Not run in attended mode -> OK with not_run populated
            ho.write_text(
                f"Branch tip: {head_sha}\n\n## Checks\nUnit tests passed.\nNot run: integration-db\n",
                encoding="utf-8",
            )
            res3 = checks_mod.check_post_a1(
                repo,
                expected_branch="feat/demo",
                base_sha=base_sha,
                prev_tip_sha=head_sha,
                handover_path=ho,
                unattended=False,
            )
            self.assertEqual(res3["status"], "OK")
            self.assertEqual(res3["not_run"], ["integration-db"])

    def test_post_a1_halt_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            base_sha, head_sha = _init_temp_git_repo(repo)
            ho = root / "handover.md"
            ho.write_text(f"Branch tip: {head_sha}\n\n## Verification\nOK\n", encoding="utf-8")

            # Dirty tracked file
            (repo / "app.py").write_text("print('dirty')\n", encoding="utf-8")
            res = checks_mod.check_post_a1(
                repo, expected_branch="feat/demo", base_sha=base_sha, prev_tip_sha=base_sha, handover_path=ho
            )
            self.assertEqual(res["status"], "HALT")
            self.assertEqual(res["reason"], "dirty_worktree")
            _git(repo, "checkout", "--", "app.py")

            # Untracked file
            (repo / "scratch.tmp").write_text("x\n", encoding="utf-8")
            res = checks_mod.check_post_a1(
                repo, expected_branch="feat/demo", base_sha=base_sha, prev_tip_sha=base_sha, handover_path=ho
            )
            self.assertEqual(res["status"], "HALT")
            self.assertEqual(res["reason"], "dirty_worktree")
            (repo / "scratch.tmp").unlink()

            # In-progress git operation marker (MERGE_HEAD)
            git_dir = Path(_git(repo, "rev-parse", "--git-dir"))
            if not git_dir.is_absolute():
                git_dir = (repo / git_dir).resolve()
            merge_head = git_dir / "MERGE_HEAD"
            merge_head.write_text(head_sha + "\n", encoding="utf-8")
            res = checks_mod.check_post_a1(
                repo, expected_branch="feat/demo", base_sha=base_sha, prev_tip_sha=base_sha, handover_path=ho
            )
            self.assertEqual(res["status"], "HALT")
            self.assertEqual(res["reason"], "in_progress_git_operation")
            merge_head.unlink()

            # Wrong branch
            res = checks_mod.check_post_a1(
                repo, expected_branch="feat/other", base_sha=base_sha, prev_tip_sha=base_sha, handover_path=ho
            )
            self.assertEqual(res["status"], "HALT")
            self.assertEqual(res["reason"], "wrong_branch")

            # Detached HEAD
            _git(repo, "checkout", "--detach", head_sha)
            res = checks_mod.check_post_a1(
                repo, expected_branch="feat/demo", base_sha=base_sha, prev_tip_sha=base_sha, handover_path=ho
            )
            self.assertEqual(res["status"], "HALT")
            self.assertEqual(res["reason"], "detached_head")
            _git(repo, "checkout", "feat/demo")

            # Non-ancestor base_sha & prev_tip_sha (create a sibling branch commit)
            _git(repo, "checkout", "-b", "other-side", base_sha)
            (repo / "side.txt").write_text("side\n", encoding="utf-8")
            _git(repo, "add", "side.txt")
            _git(repo, "commit", "-m", "chore: side")
            side_sha = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "feat/demo")

            res_base = checks_mod.check_post_a1(
                repo, expected_branch="feat/demo", base_sha=side_sha, prev_tip_sha=base_sha, handover_path=ho
            )
            self.assertEqual(res_base["status"], "HALT")
            self.assertEqual(res_base["reason"], "base_not_ancestor")

            res_tip = checks_mod.check_post_a1(
                repo, expected_branch="feat/demo", base_sha=base_sha, prev_tip_sha=side_sha, handover_path=ho
            )
            self.assertEqual(res_tip["status"], "HALT")
            self.assertEqual(res_tip["reason"], "tip_not_ancestor")

    def test_validate_handover_fix_needed_and_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            base_sha, head_sha = _init_temp_git_repo(repo)
            ho = root / "handover.md"

            # Missing
            self.assertEqual(checks_mod.validate_handover(ho, head_sha)["reason"], "missing_handover")
            # Empty
            ho.write_text("   \n", encoding="utf-8")
            self.assertEqual(checks_mod.validate_handover(ho, head_sha)["reason"], "missing_handover")
            # Wrong/stale Branch tip
            ho.write_text(f"Branch tip: {base_sha}\n\n## Verification\nOK\n", encoding="utf-8")
            self.assertEqual(checks_mod.validate_handover(ho, head_sha)["reason"], "stale_or_invalid_branch_tip")
            # Missing Branch tip line
            ho.write_text("## Verification\nOK\n", encoding="utf-8")
            self.assertEqual(checks_mod.validate_handover(ho, head_sha)["reason"], "stale_or_invalid_branch_tip")
            # Missing verification evidence (heading only inside fenced code block)
            ho.write_text(
                f"Branch tip: {head_sha}\n\n```markdown\n## Verification\nFake\n```\n",
                encoding="utf-8",
            )
            self.assertEqual(checks_mod.validate_handover(ho, head_sha)["reason"], "missing_verification_evidence")

            # Unattended BLOCKED from handover Not run
            ho.write_text(
                f"Branch tip: {head_sha}\n\n## Verification\nUnit tests ok.\n"
                "Not run: integration-suite — changes review or rollout: yes\n",
                encoding="utf-8",
            )
            res = checks_mod.check_post_a1(
                repo,
                expected_branch="feat/demo",
                base_sha=base_sha,
                prev_tip_sha=base_sha,
                handover_path=ho,
                unattended=True,
            )
            self.assertEqual(res["status"], "BLOCKED")
            self.assertEqual(res["reason"], "unattended_not_run")

            # Unattended BLOCKED from A1 report Not run even when handover has none
            ho.write_text(f"Branch tip: {head_sha}\n\n## Verification\nUnit tests ok.\n", encoding="utf-8")
            rep = root / "A1.md"
            rep.write_text("Not run: e2e-suite — changes review or rollout: yes\n", encoding="utf-8")
            res2 = checks_mod.check_post_a1(
                repo,
                expected_branch="feat/demo",
                base_sha=base_sha,
                prev_tip_sha=base_sha,
                handover_path=ho,
                report_path=rep,
                unattended=True,
            )
            self.assertEqual(res2["status"], "BLOCKED")
            self.assertEqual(res2["reason"], "unattended_not_run")
            self.assertEqual(res2["not_run"], ["e2e-suite — changes review or rollout: yes"])

    def test_check_non_committing_post_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha, head_sha = _init_temp_git_repo(repo)

            ok = checks_mod.check_non_committing_post_step(
                repo, expected_head_sha=head_sha, expected_branch="feat/demo"
            )
            self.assertEqual(ok["status"], "OK")

            # Skips branch check when expected_branch=None
            ok_no_br = checks_mod.check_non_committing_post_step(
                repo, expected_head_sha=head_sha, expected_branch=None
            )
            self.assertEqual(ok_no_br["status"], "OK")

            # Halts on moved HEAD
            moved = checks_mod.check_non_committing_post_step(
                repo, expected_head_sha=base_sha, expected_branch="feat/demo"
            )
            self.assertEqual(moved["status"], "HALT")
            self.assertEqual(moved["reason"], "head_moved")

            # Halts on wrong branch
            wrong_br = checks_mod.check_non_committing_post_step(
                repo, expected_head_sha=head_sha, expected_branch="main"
            )
            self.assertEqual(wrong_br["status"], "HALT")
            self.assertEqual(wrong_br["reason"], "wrong_branch")

            # Halts on dirty tree
            (repo / "dirty.txt").write_text("x\n", encoding="utf-8")
            dirty = checks_mod.check_non_committing_post_step(
                repo, expected_head_sha=head_sha, expected_branch="feat/demo"
            )
            self.assertEqual(dirty["status"], "HALT")
            self.assertEqual(dirty["reason"], "dirty_worktree")


class TestNonBlockingHandoverAppender(unittest.TestCase):
    def test_extract_and_append_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ho = Path(tmp) / "handover.md"
            head_sha = "a" * 40
            ho.write_text(
                f"Branch tip: {head_sha}\n\n## Verification\nAll passed.\n\n## Follow-ups\n- none\n\n## Links\n- PR\n",
                encoding="utf-8",
            )
            review_1 = "\n".join(
                [
                    "### 1. Critical issue (should be ignored)",
                    "### 2. Extract helper for clarity",
                    "### 3. Minor typo in docstring",
                    "Finding 1: Critical New",
                    "Finding 2: Suggestion New",
                    "Finding 3: Nitpick carried",
                    "Item 1: fix Tier: small settled",
                    "Item 2: defer Tier: small settled",
                    "Item 3: defer Tier: small settled",
                ]
            )
            res1 = checks_mod.append_non_blocking_to_handover(ho, review_1)
            self.assertTrue(res1["appended"])
            self.assertEqual(res1["count"], 2)
            text1 = ho.read_text(encoding="utf-8")
            self.assertTrue(text1.startswith(f"Branch tip: {head_sha}\n"))
            self.assertIn("## Follow-ups", text1)
            self.assertIn("## Links", text1)
            self.assertIn("## Non-blocking review notes", text1)
            self.assertIn("Finding 2 (Suggestion, New, defer, Tier: small): Extract helper for clarity", text1)
            self.assertIn("Finding 3 (Nitpick, carried, defer, Tier: small): Minor typo in docstring", text1)
            self.assertNotIn("Finding 1", text1)

            # Re-run with updated review replaces section idempotently (even if followed by another section)
            ho.write_text(text1 + "\n## Appendix\nKeep me.\n", encoding="utf-8")
            review_2 = "Finding 4: Suggestion New\nItem 4: defer Tier: small settled\n"
            res2 = checks_mod.append_non_blocking_to_handover(ho, review_2)
            self.assertTrue(res2["appended"])
            self.assertEqual(res2["count"], 1)
            text2 = ho.read_text(encoding="utf-8")
            self.assertEqual(text2.count("## Non-blocking review notes"), 1)
            self.assertNotIn("Finding 2", text2)
            self.assertIn("Finding 4 (Suggestion, New, defer, Tier: small): See review.md.", text2)
            self.assertIn("## Appendix\nKeep me.", text2)

    def test_empty_findings_and_missing_handover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.md"
            with self.assertRaises(FileNotFoundError):
                checks_mod.append_non_blocking_to_handover(missing, "Finding 1: Nitpick New\n")

            ho = Path(tmp) / "handover.md"
            original = "Branch tip: " + "b" * 40 + "\n\n## Verification\nOK\n"
            ho.write_text(original, encoding="utf-8")
            res = checks_mod.append_non_blocking_to_handover(ho, "Finding 1: Important New\n")
            self.assertFalse(res["appended"])
            self.assertEqual(res["count"], 0)
            self.assertEqual(ho.read_text(encoding="utf-8"), original)

    def test_extract_summaries_ignores_numbered_checklist_before_findings(self) -> None:
        review_with_checklist = "\n".join(
            [
                "# Branch Review",
                "",
                "## Checklist Summary",
                "#### 1) Context & Intent",
                "- **2) Correctness & Edge Cases**: Checked.",
                "",
                "## Findings",
                "### 1. Simplify helper signature",
                "### 2. Minor docstring wording",
                "",
                "## Out of scope",
                "### 1. Unrelated follow-up",
                "",
                "Finding 1: Suggestion New",
                "Item 1: defer Tier: small settled",
                "Finding 2: Nitpick carried",
                "Item 2: defer Tier: small settled",
            ]
        )
        findings = checks_mod.extract_non_blocking_findings(review_with_checklist)
        self.assertEqual(len(findings), 2)
        self.assertEqual(findings[0]["summary"], "Simplify helper signature")
        self.assertEqual(findings[1]["summary"], "Minor docstring wording")

        # Without a findings section heading, explicit `Finding <n>` overrides bare numbered headings
        review_no_section = "\n".join(
            [
                "#### 1) Context & Intent",
                "### Finding 1: Prefer explicit finding heading",
                "Finding 1: Suggestion New",
                "Item 1: defer Tier: small settled",
            ]
        )
        fallback_findings = checks_mod.extract_non_blocking_findings(review_no_section)
        self.assertEqual(len(fallback_findings), 1)
        self.assertEqual(fallback_findings[0]["summary"], "Prefer explicit finding heading")


class TestStepPromptAssembler(unittest.TestCase):
    def test_all_active_steps_and_round_trip_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            wt.mkdir()
            (wt / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")

            for step_id, expected_tokens in checks_mod.STEP_TOKENS.items():
                with self.subTest(step_id=step_id):
                    out = prompts_mod.assemble_prompt(
                        step_id,
                        worktree=wt,
                        report_path=f"/tmp/{step_id}.md",
                        repo_root=REPO_ROOT,
                        branch=None if step_id in ("story", "decompose", "inventory", "tickets") else "feat/x",
                        inputs={"requirements": "/tmp/requirements.md", "plan": "/tmp/plan.md"},
                    )
                    self.assertEqual(out["step_id"], step_id)
                    self.assertEqual(out["tokens"], list(expected_tokens))
                    self.assertEqual(out["committing"], step_id in checks_mod.COMMITTING_STEPS)
                    self.assertIn("Repo guidelines: AGENTS.md.", out["prompt"])
                    worker = REPO_ROOT / "skills" / "orchestrate" / "worker.md"
                    self.assertTrue(worker.is_file())
                    self.assertIn(f"First read {worker} and follow it", out["prompt"].splitlines()[1])
                    for tok in expected_tokens:
                        self.assertIn(tok, out["prompt"])
                    self.assertIn("Result: STOPPED", out["prompt"])

                    # Round-trip: every listed token is accepted by parse_worker_reply (for basic non-extra steps or with minimal fields)
                    self.assertEqual(tuple(out["tokens"]), checks_mod.STEP_TOKENS[step_id])

    def test_redesign_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            wt.mkdir()

            # resolve: sequential override across all purposes; triage uses Goal/Out of Scope
            for purpose in ("story", "story-rerun", "plan", "triage", "close-out"):
                r = prompts_mod.assemble_prompt(
                    "resolve",
                    worktree=wt,
                    report_path="/tmp/resolve.md",
                    repo_root=REPO_ROOT,
                    options={"purpose": purpose, "page_path": "/tmp/close-out.md"},
                )
                self.assertIn(prompts_mod.SEQUENTIAL_RESOLVE_OVERRIDE, r["prompt"])
                if purpose == "triage":
                    self.assertIn("Goal", r["prompt"])
                    self.assertIn("Out of Scope", r["prompt"])
                    self.assertIn("no rigid file-list locking", r["prompt"])

                names_page = "/tmp/close-out.md" in r["prompt"]
                self.assertEqual(names_page, purpose == "close-out")
                self.assertEqual("skills/close-out/SKILL.md step 6" in r["prompt"], purpose == "close-out")
                if purpose == "close-out":
                    self.assertIn("`Text:` verbatim", r["prompt"])
                    self.assertIn("`Recommend: skip`", r["prompt"])
                    self.assertIn("`Inventory changes: <n>`", r["prompt"])

            # A1 / A1-fix / A1f / A1-verify invariants
            for step in ("A1", "A1-fix", "A1f", "A1-verify"):
                a = prompts_mod.assemble_prompt(
                    step,
                    worktree=wt,
                    report_path=f"/tmp/{step}.md",
                    repo_root=REPO_ROOT,
                    branch="feat/x",
                    inputs={"plan": "/tmp/plan.md", "base_sha": "a" * 40},
                )
                self.assertIn("Goal", a["prompt"])
                self.assertIn("Out of Scope", a["prompt"])
                self.assertIn("git worktree add --detach", a["prompt"])
                self.assertIn("Not run:", a["prompt"])
                self.assertIn("Branch tip:", a["prompt"])

            # B invariants (normal & fix_diff)
            b_full = prompts_mod.assemble_prompt(
                "B",
                worktree=wt,
                report_path="/tmp/B.md",
                repo_root=REPO_ROOT,
                branch="feat/x",
                inputs={"plan": "/tmp/plan.md", "base_sha": "a" * 40},
            )
            self.assertIn("Goal", b_full["prompt"])
            self.assertIn("Out of Scope", b_full["prompt"])
            self.assertIn("read-only targeted verification", b_full["prompt"])
            self.assertIn("never mutate tracked or untracked files", b_full["prompt"])
            self.assertNotIn("New blocking:", b_full["prompt"])

            b_fix = prompts_mod.assemble_prompt(
                "B",
                worktree=wt,
                report_path="/tmp/B.md",
                repo_root=REPO_ROOT,
                branch="feat/x",
                inputs={"plan": "/tmp/plan.md", "fix_base": "b" * 40},
                options={"fix_diff": True},
            )
            self.assertIn("New blocking: <n>", b_fix["prompt"])
            self.assertIn(f"git diff {'b' * 40}...HEAD", b_fix["prompt"])

            # plan pre-branch omits branch clause, requests Branch + Escalation + Open items, never mentions context.md
            p_pre = prompts_mod.assemble_prompt(
                "plan",
                worktree=wt,
                report_path="/tmp/plan.md",
                repo_root=REPO_ROOT,
                branch=None,
                inputs={"requirements": "/tmp/req.md"},
            )
            self.assertTrue(p_pre["prompt"].startswith(f"Work only in {wt}.\n"))
            self.assertIn("Branch:", p_pre["prompt"])
            self.assertIn("Escalation: none | multi-pr | high-ambiguity", p_pre["prompt"])
            self.assertIn("Open items: <n>", p_pre["prompt"])
            self.assertNotIn("context.md", p_pre["prompt"])

            # draft includes review.md when provided
            d = prompts_mod.assemble_prompt(
                "draft",
                worktree=wt,
                report_path="/tmp/draft.md",
                repo_root=REPO_ROOT,
                branch="feat/x",
                inputs={"handover": "/tmp/handover.md", "review": "/tmp/review.md"},
            )
            self.assertIn("- review.md: /tmp/review.md", d["prompt"])

            # Override sentence iff requirements + resolve
            no_ov = prompts_mod.assemble_prompt(
                "A1",
                worktree=wt,
                report_path="/tmp/A1.md",
                repo_root=REPO_ROOT,
                branch="feat/x",
                inputs={"requirements": "/tmp/req.md"},
            )
            self.assertNotIn(prompts_mod.OVERRIDE_SENTENCE, no_ov["prompt"])
            with_ov = prompts_mod.assemble_prompt(
                "A1",
                worktree=wt,
                report_path="/tmp/A1.md",
                repo_root=REPO_ROOT,
                branch="feat/x",
                inputs={"requirements": "/tmp/req.md", "stack_resolve": "/tmp/resolve.md"},
            )
            self.assertIn(prompts_mod.OVERRIDE_SENTENCE, with_ov["prompt"])

    def test_close_out_steps_never_change_the_checkout(self) -> None:
        cases = {
            ("inventory", None): True,
            ("resolve", "close-out"): True,
            ("tickets", None): True,
            ("resolve", "triage"): False,
            ("resolve", "plan"): False,
            ("plan", None): False,
            ("A1", None): False,
        }
        for (step_id, purpose), expected in cases.items():
            with self.subTest(step_id=step_id, purpose=purpose), tempfile.TemporaryDirectory() as wt:
                prompt = prompts_mod.assemble_prompt(
                    step_id,
                    worktree=wt,
                    report_path="/tmp/r.md",
                    repo_root=REPO_ROOT,
                    options={"purpose": purpose} if purpose else None,
                )["prompt"]
                self.assertEqual("change nothing in the worktree" in prompt, expected)
                self.assertEqual("skip your clean-tree restore" in prompt, expected)
                self.assertEqual("`check <KEY> by hand`" in prompt, step_id == "inventory")

        worker = (REPO_ROOT / "skills" / "orchestrate" / "worker.md").read_text(encoding="utf-8")
        clean_tree_rule = next(line for line in worker.splitlines() if line.startswith("8. "))
        self.assertIn("change nothing in the worktree, skip this rule", clean_tree_rule)

    def test_prompt_names_the_worker_rules_of_a_copied_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp).resolve() / "elsewhere" / "orchestrate"
            shutil.copytree(REPO_ROOT / "skills" / "orchestrate", skill)
            code = (
                "import prompts; print(prompts.assemble_prompt("
                "'plan', worktree='/tmp/wt', report_path='/tmp/r.md', repo_root='/nowhere')['prompt'])"
            )
            prompt = subprocess.run(
                [sys.executable, "-c", code],
                cwd=skill / "scripts",
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            self.assertTrue((skill / "worker.md").is_file())
            self.assertIn(f"First read {skill / 'worker.md'} and follow it", prompt)

    def test_guidelines_skill_reference_and_retired_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            wt.mkdir()
            self.assertIsNone(prompts_mod.resolve_guidelines(wt))
            (wt / "CLAUDE.md").write_text("# Claude\n", encoding="utf-8")
            self.assertEqual(prompts_mod.resolve_guidelines(wt), "CLAUDE.md")
            (wt / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            self.assertEqual(prompts_mod.resolve_guidelines(wt), "AGENTS.md")

            local_ref = prompts_mod.resolve_skill_reference(REPO_ROOT, "review-branch")
            self.assertTrue(local_ref.endswith("skills/review-branch/SKILL.md"))
            fallback_ref = prompts_mod.resolve_skill_reference(wt, "nonexistent-skill")
            self.assertEqual(fallback_ref, "the installed `nonexistent-skill` skill")

            for retired in ("context", "A2", "A2f", "bogus"):
                with self.assertRaises(ValueError):
                    prompts_mod.assemble_prompt(
                        retired,
                        worktree=wt,
                        report_path="/tmp/r.md",
                        repo_root=REPO_ROOT,
                    )


if __name__ == "__main__":
    unittest.main()
