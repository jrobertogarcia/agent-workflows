"""Unit and temp-repo integration tests for orchestrate git, PR, comments, and restack CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "orchestrate" / "scripts"
CTL_PATH = SCRIPTS_DIR / "ctl.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from comments import fetch_comments, parse_paginated_json  # noqa: E402
from draft import lint_pr_draft, parse_pr_draft  # noqa: E402
from git_pr import create_branch, fresh_trunk, run_release  # noqa: E402
from restack import compare_patch_ids, compute_patch_ids, restack_layers, rollback_refs  # noqa: E402
from state import new_stack, save_stack  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd}:\nstdout={res.stdout}\nstderr={res.stderr}"
        )
    return res.stdout.strip()


def _init_repo_with_origin(tmp: Path) -> tuple[Path, Path]:
    """Create a bare origin repo and a working clone with initial main commit."""
    origin = tmp / "origin.git"
    work = tmp / "work"
    _git(tmp, "init", "--bare", "-b", "main", str(origin))
    _git(tmp, "clone", str(origin), str(work))
    _git(work, "config", "user.name", "Test User")
    _git(work, "config", "user.email", "test@example.com")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "-m", "initial commit")
    _git(work, "push", "-u", "origin", "main")
    return origin, work


def _commit_file(repo: Path, rel_path: str, content: str, message: str) -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _completed(args: list[str], returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


class DraftLintTests(unittest.TestCase):
    def _valid_draft(self, tip: str = SHA_A, body: str | None = None) -> str:
        default_body = (
            "## Why\n"
            "Fix deterministic release checks.\n\n"
            "## What\n"
            "- Add draft linter\n"
            "- Add release plumbing\n\n"
            "## Design\n"
            "Zero-dependency stdlib modules.\n\n"
            "## Tested\n"
            "Ran unittest suite.\n"
            "Parent: https://github.com/org/repo/pull/10\n"
            "Ticket: https://tracker.example.com/PROJ-1\n"
        )
        return (
            f"Branch tip: {tip}\n"
            "Missing links: none\n"
            "Title: feat(orchestrate): add git and PR plumbing\n"
            "\n"
            f"{body if body is not None else default_body}"
        )

    def test_happy_path_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            handover = Path(tmpdir) / "handover.md"
            handover.write_text(
                "# Handover\n\n## Links\n- [Ticket](https://tracker.example.com/PROJ-1)\n",
                encoding="utf-8",
            )
            res = lint_pr_draft(
                self._valid_draft(),
                approved_sha=SHA_A,
                handover_path=handover,
                parent_pr_url="https://github.com/org/repo/pull/10",
                changed_files=4,
            )
            self.assertEqual(res["status"], "PASS")
            self.assertTrue(res["passed"])
            self.assertTrue(res["envelope_ok"])
            self.assertEqual(res["failures"], [])

    def test_envelope_failures(self) -> None:
        # Wrong tip vs approved_sha
        res_tip = lint_pr_draft(self._valid_draft(tip=SHA_A), approved_sha=SHA_B, check_body=False)
        self.assertEqual(res_tip["status"], "FAIL")
        self.assertFalse(res_tip["envelope_ok"])
        self.assertTrue(any("Branch tip mismatch" in f for f in res_tip["failures"]))

        # Missing header fields, non-blank line 4, empty body
        bad = "Not a tip\nMissing links: \nTitle: \nnot blank\n   \n"
        parsed = parse_pr_draft(bad)
        self.assertFalse(parsed["envelope_ok"])
        self.assertGreaterEqual(len(parsed["envelope_errors"]), 5)

    def test_headings_without_and_with_template_and_fenced_blocks(self) -> None:
        # Headingless body (0 headings) passes
        res_headingless = lint_pr_draft(
            self._valid_draft(body="Fix typo in retry delay constant.\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_headingless["status"], "PASS", res_headingless)

        # Adaptive ## and ### headings pass
        body_adaptive = (
            "Migrate PR descriptions to adaptive sections.\n\n"
            "## Root cause\n"
            "Fixed skeleton headings created boilerplate on trivial PRs.\n\n"
            "## Design\n"
            "Replace rigid heading allowlists with structural hygiene checks.\n\n"
            "### Trade-offs\n"
            "Keep template parity strict while relaxing untemplated headings.\n"
        )
        res_adaptive = lint_pr_draft(self._valid_draft(body=body_adaptive), approved_sha=SHA_A)
        self.assertEqual(res_adaptive["status"], "PASS", res_adaptive)

        # H1 heading fails Check 1
        body_h1 = "# Top Level Title\nDetails here.\n"
        res_h1 = lint_pr_draft(self._valid_draft(body=body_h1), approved_sha=SHA_A)
        self.assertEqual(res_h1["status"], "FAIL")
        self.assertTrue(any("Check 1 (Headings)" in f and "H1" in f for f in res_h1["failures"]))

        # Empty section before another heading fails
        body_empty_mid = "## Changes\n\n## Design\nKept zero dependencies.\n"
        res_empty_mid = lint_pr_draft(self._valid_draft(body=body_empty_mid), approved_sha=SHA_A)
        self.assertEqual(res_empty_mid["status"], "FAIL")
        self.assertTrue(
            any("empty section 'Changes'" in f for f in res_empty_mid["failures"]),
            res_empty_mid["failures"],
        )

        # Empty section at EOF fails
        body_empty_eof = "## Changes\nUpdated parser.\n\n## Rollout\n\n"
        res_empty_eof = lint_pr_draft(self._valid_draft(body=body_empty_eof), approved_sha=SHA_A)
        self.assertEqual(res_empty_eof["status"], "FAIL")
        self.assertTrue(
            any("empty section 'Rollout'" in f for f in res_empty_eof["failures"]),
            res_empty_eof["failures"],
        )

        # Placeholder-only sections fail
        for placeholder in ("N/A", "n/a.", "TBD", "TODO", "- N/A"):
            with self.subTest(placeholder=placeholder):
                body_ph = f"## Design\n{placeholder}\n"
                res_ph = lint_pr_draft(self._valid_draft(body=body_ph), approved_sha=SHA_A)
                self.assertEqual(res_ph["status"], "FAIL", res_ph)
                self.assertTrue(
                    any("placeholder-only section 'Design'" in f for f in res_ph["failures"]),
                    res_ph["failures"],
                )

        # Section with only a fenced code block is not empty; prose mentioning TODO is not placeholder-only
        body_code_and_todo = (
            "## Visuals\n"
            "```text\n"
            "TODO\n"
            "```\n\n"
            "## Changes\n"
            "- Remove stale TODO comments.\n"
        )
        res_code_todo = lint_pr_draft(self._valid_draft(body=body_code_and_todo), approved_sha=SHA_A)
        self.assertEqual(res_code_todo["status"], "PASS", res_code_todo)

        # Headings inside ``` and ~~~ fences (including # Fake H1) are ignored
        body_fenced = (
            "## Changes\n- Item\n"
            "```markdown\n# Fake H1 Inside Backticks\n```\n"
            "~~~\n## Fake Heading Inside Tildes\n~~~\n"
        )
        res_fenced = lint_pr_draft(self._valid_draft(body=body_fenced), approved_sha=SHA_A)
        self.assertEqual(res_fenced["status"], "PASS", res_fenced)

        # With template: exact heading match required
        with tempfile.TemporaryDirectory() as tmpdir:
            tpl = Path(tmpdir) / "PULL_REQUEST_TEMPLATE.md"
            tpl.write_text("## Summary\n<!-- unverified placeholder -->\n## Verification\n", encoding="utf-8")
            matching_body = (
                "## Summary\n"
                "<!-- unverified placeholder -->\n"
                "- 1\n- 2\n- 3\n- 4\n- 5\n- 6\n- 7\n- 8\n"
                "## Verification\n"
                "Tests pass.\n"
            )
            res_tpl = lint_pr_draft(
                self._valid_draft(body=matching_body),
                approved_sha=SHA_A,
                template_path=tpl,
            )
            self.assertEqual(res_tpl["status"], "PASS", res_tpl)

            wrong_tpl_body = "## Summary\nOk.\n"
            res_tpl_fail = lint_pr_draft(
                self._valid_draft(body=wrong_tpl_body),
                approved_sha=SHA_A,
                template_path=tpl,
            )
            self.assertEqual(res_tpl_fail["status"], "FAIL")
            self.assertTrue(any("do not match template headings" in f for f in res_tpl_fail["failures"]))

    def test_process_vocabulary_and_template_line_skip(self) -> None:
        phrases = [
            "We assumed this works.",
            "Value was INFERRED from logs.",
            "This remains unverified.",
            "Migration not yet verified.",
            "Edge case not checked.",
            "Open question: should we cache?",
        ]
        for phrase in phrases:
            body = f"## Why\n{phrase}\n\n## What\n- Item\n"
            res = lint_pr_draft(self._valid_draft(body=body), approved_sha=SHA_A)
            self.assertEqual(res["status"], "FAIL", f"Expected FAIL for {phrase!r}")
            self.assertTrue(any("Process vocabulary" in f for f in res["failures"]))

    def test_bounds_bullet_list_cap_and_long_lines(self) -> None:
        # Line > 160 chars without a URL passes
        long_no_url = "x" * 161
        res_long = lint_pr_draft(
            self._valid_draft(body=f"## Summary\n{long_no_url}\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_long["status"], "PASS", res_long)

        # Single top-level bullet list of 12 items (including nested sub-bullets) passes
        twelve_with_nested = "\n".join(
            f"- bullet {i}\n  - nested {i}a\n  - nested {i}b" for i in range(1, 13)
        )
        res_12 = lint_pr_draft(
            self._valid_draft(body=f"## Changes\n{twelve_with_nested}\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_12["status"], "PASS", res_12)

        # Single top-level bullet list of 13 items fails (tight)
        thirteen_tight = "\n".join(f"- bullet {i}" for i in range(1, 14))
        res_13_tight = lint_pr_draft(
            self._valid_draft(body=f"## Changes\n{thirteen_tight}\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_13_tight["status"], "FAIL")
        self.assertTrue(
            any("Check 3 (Bounds)" in f and "13 items (cap 12)" in f for f in res_13_tight["failures"]),
            res_13_tight["failures"],
        )

        # Single top-level bullet list of 13 items fails (loose with blank lines)
        thirteen_loose = "\n\n".join(f"- bullet {i}" for i in range(1, 14))
        res_13_loose = lint_pr_draft(
            self._valid_draft(body=f"## Changes\n{thirteen_loose}\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_13_loose["status"], "FAIL")
        self.assertTrue(
            any("Check 3 (Bounds)" in f and "13 items (cap 12)" in f for f in res_13_loose["failures"]),
            res_13_loose["failures"],
        )

        # Single top-level bullet list of 13 items fails in headingless body
        res_13_headingless = lint_pr_draft(
            self._valid_draft(body=f"Opening intent.\n\n{thirteen_tight}\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_13_headingless["status"], "FAIL")
        self.assertTrue(
            any("Check 3 (Bounds)" in f and "13 items (cap 12)" in f for f in res_13_headingless["failures"]),
            res_13_headingless["failures"],
        )

        # Two separate lists of 8 items each (separated by heading or prose) pass
        eight_a = "\n".join(f"- first {i}" for i in range(1, 9))
        eight_b = "\n".join(f"- second {i}" for i in range(1, 9))
        res_two_heading = lint_pr_draft(
            self._valid_draft(body=f"## Changes\n{eight_a}\n\n## Rollout\n{eight_b}\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_two_heading["status"], "PASS", res_two_heading)

        res_two_prose = lint_pr_draft(
            self._valid_draft(body=f"## Changes\n{eight_a}\n\nAdditional context.\n\n{eight_b}\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_two_prose["status"], "PASS", res_two_prose)

        # >12 bullets inside fenced code blocks pass
        fenced_bullets = "\n".join(f"- fenced {i}" for i in range(1, 16))
        res_fenced = lint_pr_draft(
            self._valid_draft(body=f"## Changes\n```markdown\n{fenced_bullets}\n```\n"),
            approved_sha=SHA_A,
        )
        self.assertEqual(res_fenced["status"], "PASS", res_fenced)

        # >12 verbatim template bullet lines are skipped and pass
        with tempfile.TemporaryDirectory() as tmpdir:
            tpl_bullets = "\n".join(f"- [ ] template item {i}" for i in range(1, 16))
            tpl = Path(tmpdir) / "PULL_REQUEST_TEMPLATE.md"
            tpl.write_text(f"## Checklist\n{tpl_bullets}\n", encoding="utf-8")
            res_tpl = lint_pr_draft(
                self._valid_draft(body=f"## Checklist\n{tpl_bullets}\n"),
                approved_sha=SHA_A,
                template_path=tpl,
            )
            self.assertEqual(res_tpl["status"], "PASS", res_tpl)

    def test_missing_links_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            handover = Path(tmpdir) / "handover.md"
            handover.write_text(
                "## Links\n- https://tracker.example.com/MISSING-1\n",
                encoding="utf-8",
            )
            res = lint_pr_draft(
                self._valid_draft(body="## Why\nOk.\n\n## What\n- Item\n"),
                approved_sha=SHA_A,
                handover_path=handover,
                parent_pr_url="https://github.com/org/repo/pull/99",
            )
            self.assertEqual(res["status"], "FAIL")
            self.assertTrue(any("MISSING-1" in f for f in res["failures"]))
            self.assertTrue(any("pull/99" in f for f in res["failures"]))

    def test_accepts_legacy_git_kwargs_without_invoking_runner(self) -> None:
        called = False

        def fail_if_called(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
            nonlocal called
            called = True
            return _completed(args, 0, "")

        res = lint_pr_draft(
            self._valid_draft(),
            approved_sha=SHA_A,
            changed_files=2,
            worktree=".",
            base_sha="--output=evil",
            tip_sha="-n",
            git_runner=fail_if_called,
        )
        self.assertEqual(res["status"], "PASS", res)
        self.assertFalse(called)


class BranchPlumbingTests(unittest.TestCase):
    def test_fresh_trunk_tolerates_other_worktree_behind_and_creates_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            origin, work_main = _init_repo_with_origin(tmp)
            # Create a second worktree on a separate branch; work_main keeps local `main` checked out.
            work_feat = tmp / "work-feat"
            _git(work_main, "worktree", "add", "-b", "chore/tmp", str(work_feat), "main")

            # Advance origin/main from a third clone so work_main's local `main` falls behind.
            pusher = tmp / "pusher"
            _git(tmp, "clone", str(origin), str(pusher))
            _git(pusher, "config", "user.name", "Pusher")
            _git(pusher, "config", "user.email", "pusher@example.com")
            new_origin_sha = _commit_file(pusher, "upstream.txt", "ahead\n", "upstream commit")
            _git(pusher, "push", "origin", "main")

            ft = fresh_trunk(work_feat, "main")
            self.assertEqual(ft["status"], "OK")
            self.assertEqual(ft["origin_trunk_sha"], new_origin_sha)
            self.assertTrue(ft["local_trunk_behind"])
            self.assertFalse(ft["local_trunk_updated"])
            self.assertEqual(Path(ft["trunk_worktree"]).resolve(), work_main.resolve())

            cb = create_branch(work_feat, "feat/from-origin", "main")
            self.assertEqual(cb["status"], "OK")
            self.assertEqual(cb["base_sha"], new_origin_sha)
            self.assertEqual(_git(work_feat, "branch", "--show-current"), "feat/from-origin")
            self.assertEqual(_git(work_feat, "rev-parse", "HEAD"), new_origin_sha)
            self.assertTrue(cb["local_trunk_behind"])

            # Re-running on existing branch at origin/main succeeds.
            cb_again = create_branch(work_feat, "feat/from-origin", "main")
            self.assertEqual(cb_again["status"], "OK")

            # Commit ahead of origin/main causes existing-branch check to halt.
            _commit_file(work_feat, "local.txt", "ahead\n", "local commit")
            cb_ahead = create_branch(work_feat, "feat/from-origin", "main")
            self.assertEqual(cb_ahead["status"], "HALT")
            self.assertEqual(cb_ahead["reason"], "branch_ahead_of_trunk")

            # Dirty worktree halts.
            (work_feat / "untracked.txt").write_text("dirty\n", encoding="utf-8")
            cb_dirty = create_branch(work_feat, "feat/another", "main")
            self.assertEqual(cb_dirty["status"], "HALT")
            self.assertEqual(cb_dirty["reason"], "dirty_worktree")

    def test_fresh_trunk_fast_forwards_when_trunk_not_checked_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            origin, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/base")

            pusher = tmp / "pusher"
            _git(tmp, "clone", str(origin), str(pusher))
            _git(pusher, "config", "user.name", "Pusher")
            _git(pusher, "config", "user.email", "pusher@example.com")
            new_sha = _commit_file(pusher, "u.txt", "u\n", "upstream")
            _git(pusher, "push", "origin", "main")

            ft = fresh_trunk(work, "main")
            self.assertEqual(ft["status"], "OK")
            self.assertTrue(ft["local_trunk_updated"])
            self.assertFalse(ft["local_trunk_behind"])
            self.assertEqual(_git(work, "rev-parse", "refs/heads/main"), new_sha)

    def test_create_branch_on_parent_stacked_guards_and_gh_stack(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/l1")
            l1_sha = _commit_file(work, "l1.txt", "l1\n", "layer 1")
            _git(work, "push", "-u", "origin", "feat/l1")

            gh_calls: list[list[str]] = []
            state = {"tracked": False}

            def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                gh_calls.append(args)
                if args[:3] == ["stack", "view", "--json"]:
                    branches = [{"name": "feat/l1"}] if state["tracked"] else []
                    return _completed(args, 0, json.dumps({"branches": branches}))
                if args[:2] == ["stack", "init"]:
                    state["tracked"] = True
                    return _completed(args, 0, "")
                if args[:2] == ["stack", "add"]:
                    _git(Path(cwd), "switch", "-c", args[2])
                    return _completed(args, 0, "")
                return _completed(args, 1, "", "unexpected gh call")

            res = create_branch(
                work,
                "feat/l2",
                "main",
                parent="feat/l1",
                open_layers=["feat/l1"],
                gh_runner=fake_gh,
            )
            self.assertEqual(res["status"], "OK", res)
            self.assertEqual(res["target_branch"], "feat/l1")
            self.assertEqual(res["base_sha"], l1_sha)
            self.assertEqual(_git(work, "branch", "--show-current"), "feat/l2")
            self.assertTrue(any(c[:2] == ["stack", "init"] for c in gh_calls))
            self.assertTrue(any(c == ["stack", "add", "feat/l2"] for c in gh_calls))

            # Out-of-sync open layer halts
            _git(work, "switch", "feat/l1")
            _commit_file(work, "l1-extra.txt", "extra\n", "unpushed l1")
            res_sync = create_branch(
                work,
                "feat/l3",
                "main",
                parent="feat/l1",
                open_layers=["feat/l1"],
                gh_runner=fake_gh,
            )
            self.assertEqual(res_sync["status"], "HALT")
            self.assertEqual(res_sync["reason"], "open_layer_out_of_sync")


class ReleasePlumbingTests(unittest.TestCase):
    def _write_draft(self, path: Path, tip: str, title: str = "feat: ship", body: str = "## Why\nOk\n\n## What\n- Ship\n") -> Path:
        path.write_text(
            f"Branch tip: {tip}\nMissing links: none\nTitle: {title}\n\n{body}",
            encoding="utf-8",
        )
        return path

    def test_pre_creation_draft_enforced_in_unattended_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/unatt")
            tip = _commit_file(work, "a.txt", "a\n", "feat commit")
            draft_file = self._write_draft(tmp / "pr-draft.md", tip)

            # Set up stack.json with unattended: true
            state_root = tmp / "state"
            stack = new_stack("my-stack", "main", unattended=True, now="2026-01-01T00:00:00Z")
            save_stack(state_root, "my-stack", stack, now="2026-01-01T00:00:00Z")

            create_argv_seen: list[list[str]] = []
            created = {"done": False, "isDraft": True}

            def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                if args[:2] == ["pr", "view"]:
                    if not created["done"]:
                        return _completed(args, 1, "", "no pull requests found")
                    return _completed(
                        args,
                        0,
                        json.dumps(
                            {
                                "number": 42,
                                "state": "OPEN",
                                "baseRefName": "main",
                                "headRefOid": tip,
                                "title": "feat: ship",
                                "body": "## Why\nOk\n\n## What\n- Ship\n",
                                "isDraft": created["isDraft"],
                                "url": "https://github.com/org/repo/pull/42",
                            }
                        ),
                    )
                if args[:2] == ["pr", "create"]:
                    # Assert --draft is present AT INVOCATION TIME before gh ever creates the PR.
                    self.assertIn("--draft", args)
                    create_argv_seen.append(args)
                    created["done"] = True
                    return _completed(args, 0, "https://github.com/org/repo/pull/42\n")
                return _completed(args, 1, "", f"unexpected: {args}")

            res = run_release(
                work,
                "feat/unatt",
                "main",
                tip,
                draft_file,
                state_root=state_root,
                stack_name="my-stack",
                gh_runner=fake_gh,
            )
            self.assertEqual(res["status"], "OK", res)
            self.assertTrue(res["is_draft"])
            self.assertTrue(res["unattended"])
            self.assertEqual(len(create_argv_seen), 1)
            self.assertEqual(_git(work, "ls-remote", "origin", "refs/heads/feat/unatt").split()[0], tip)

            # Post-release isDraft: false halts with pr_not_draft and gh pr ready --undo guidance.
            created["isDraft"] = False
            res_not_draft = run_release(
                work,
                "feat/unatt",
                "main",
                tip,
                draft_file,
                unattended=True,
                gh_runner=fake_gh,
            )
            self.assertEqual(res_not_draft["status"], "HALT")
            self.assertEqual(res_not_draft["reason"], "pr_not_draft")
            self.assertIn("gh pr ready --undo 42", res_not_draft["message"])

    def test_attended_create_edit_idempotent_skip_and_already_merged(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/att")
            tip = _commit_file(work, "a.txt", "a\n", "commit")
            draft_file = self._write_draft(tmp / "pr-draft.md", tip, title="feat: ship", body="## Why\nOk\n\n## What\n- Ship\n")

            pr_state: dict[str, Any] = {"exists": False, "title": "", "body": "", "state": "OPEN"}
            calls: list[list[str]] = []

            def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                calls.append(args)
                if args[:2] == ["pr", "view"]:
                    if not pr_state["exists"]:
                        return _completed(args, 1, "", "not found")
                    return _completed(
                        args,
                        0,
                        json.dumps(
                            {
                                "number": 7,
                                "state": pr_state["state"],
                                "baseRefName": "main",
                                "headRefOid": tip,
                                "title": pr_state["title"],
                                "body": pr_state["body"],
                                "isDraft": False,
                                "url": "https://github.com/org/repo/pull/7",
                            }
                        ),
                    )
                if args[:2] == ["pr", "create"]:
                    self.assertNotIn("--draft", args)
                    pr_state["exists"] = True
                    pr_state["title"] = "feat: ship"
                    pr_state["body"] = "## Why\r\nOk  \r\n\r\n## What\r\n- Ship\r\n"
                    return _completed(args, 0, "https://github.com/org/repo/pull/7")
                if args[:2] == ["pr", "edit"]:
                    pr_state["title"] = "feat: updated"
                    pr_state["body"] = "## Why\nUpdated\n\n## What\n- Ship\n"
                    return _completed(args, 0, "")
                return _completed(args, 1, "", "unexpected")

            # 1. Attended create omits --draft
            res1 = run_release(work, "feat/att", "main", tip, draft_file, unattended=False, gh_runner=fake_gh)
            self.assertEqual(res1["status"], "OK")
            self.assertFalse(res1["skipped_push_and_edit"])

            # 2. Idempotent skip when CRLF/trailing whitespace differs only
            calls.clear()
            res2 = run_release(work, "feat/att", "main", tip, draft_file, unattended=False, gh_runner=fake_gh)
            self.assertEqual(res2["status"], "OK")
            self.assertTrue(res2["skipped_push_and_edit"])
            self.assertFalse(any(c[:2] == ["pr", "edit"] for c in calls))

            # 3. Edit when title/body differ
            self._write_draft(draft_file, tip, title="feat: updated", body="## Why\nUpdated\n\n## What\n- Ship\n")
            calls.clear()
            res3 = run_release(work, "feat/att", "main", tip, draft_file, unattended=False, gh_runner=fake_gh)
            self.assertEqual(res3["status"], "OK")
            self.assertTrue(any(c[:2] == ["pr", "edit"] for c in calls))

            # 4. Already merged
            pr_state["state"] = "MERGED"
            res4 = run_release(work, "feat/att", "main", tip, draft_file, unattended=False, gh_runner=fake_gh)
            self.assertEqual(res4["status"], "ALREADY_MERGED")

    def test_release_guards_and_pushed_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            origin, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/guard")
            tip = _commit_file(work, "g.txt", "g\n", "guard commit")
            draft_file = self._write_draft(tmp / "pr-draft.md", tip)

            # Tip mismatch in draft
            res_tip = run_release(work, "feat/guard", "main", SHA_B, draft_file)
            self.assertEqual(res_tip["status"], "HALT")
            self.assertEqual(res_tip["reason"], "draft_tip_mismatch")

            # HEAD mismatch
            self._write_draft(draft_file, SHA_B)
            res_head = run_release(work, "feat/guard", "main", SHA_B, draft_file)
            self.assertEqual(res_head["status"], "HALT")
            self.assertEqual(res_head["reason"], "head_mismatch")
            self._write_draft(draft_file, tip)

            # Wrong PR base when target is trunk
            def wrong_base_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                return _completed(
                    args,
                    0,
                    json.dumps(
                        {
                            "number": 9,
                            "state": "OPEN",
                            "baseRefName": "other-base",
                            "headRefOid": tip,
                            "title": "t",
                            "body": "b",
                            "isDraft": False,
                            "url": "https://github.com/org/repo/pull/9",
                        }
                    ),
                )

            res_base = run_release(work, "feat/guard", "main", tip, draft_file, gh_runner=wrong_base_gh)
            self.assertEqual(res_base["status"], "HALT")
            self.assertEqual(res_base["reason"], "wrong_pr_base")

            # Remote has unintegrated commits (git cherry '+')
            pusher = tmp / "pusher"
            _git(tmp, "clone", str(origin), str(pusher))
            _git(pusher, "config", "user.name", "Other")
            _git(pusher, "config", "user.email", "other@example.com")
            _git(pusher, "switch", "-c", "feat/guard")
            _commit_file(pusher, "remote_only.txt", "r\n", "remote only commit")
            _git(pusher, "push", "-u", "origin", "feat/guard")

            def no_pr_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                return _completed(args, 1, "", "no pr")

            res_cherry = run_release(work, "feat/guard", "main", tip, draft_file, gh_runner=no_pr_gh)
            self.assertEqual(res_cherry["status"], "HALT")
            self.assertEqual(res_cherry["reason"], "remote_has_unintegrated_commits")

            # PUSHED fallback when gh pr create fails on a clean branch
            _git(work, "switch", "-c", "feat/pushed-only", "main")
            tip2 = _commit_file(work, "p.txt", "p\n", "p commit")
            self._write_draft(draft_file, tip2, title="feat: fallback")

            def failing_create_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                if args[:2] == ["pr", "view"]:
                    return _completed(args, 1, "", "not found")
                if args[:2] == ["pr", "create"]:
                    return _completed(args, 1, "", "HTTP 403: Resource not accessible")
                return _completed(args, 1, "", "unexpected")

            res_pushed = run_release(work, "feat/pushed-only", "main", tip2, draft_file, gh_runner=failing_create_gh)
            self.assertEqual(res_pushed["status"], "PUSHED")
            self.assertEqual(res_pushed["title"], "feat: fallback")
            self.assertEqual(_git(work, "ls-remote", "origin", "refs/heads/feat/pushed-only").split()[0], tip2)

    def test_atomic_multi_layer_push_and_stack_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/l1")
            old_l1 = _commit_file(work, "l1.txt", "v1\n", "l1 v1")
            _git(work, "push", "-u", "origin", "feat/l1")

            _git(work, "switch", "-c", "feat/l2")
            old_l2 = _commit_file(work, "l2.txt", "v1\n", "l2 v1")
            _git(work, "push", "-u", "origin", "feat/l2")

            # Advance l1 and rebase l2 onto it
            _git(work, "switch", "feat/l1")
            new_l1 = _commit_file(work, "l1.txt", "v2\n", "l1 v2")
            _git(work, "rebase", "--onto", "feat/l1", old_l1, "feat/l2")
            new_l2 = _git(work, "rev-parse", "refs/heads/feat/l2")
            _git(work, "switch", "feat/l1")
            draft_file = self._write_draft(tmp / "pr-draft.md", new_l1)

            link_called = {"called": False}

            def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                if args[:3] == ["pr", "view", "feat/l1"]:
                    return _completed(
                        args,
                        0,
                        json.dumps(
                            {
                                "number": 11,
                                "state": "OPEN",
                                "baseRefName": "feat/l0",
                                "headRefOid": new_l1,
                                "title": "old",
                                "body": "old",
                                "isDraft": False,
                                "url": "https://github.com/org/repo/pull/11",
                            }
                        ),
                    )
                if args[:3] == ["pr", "view", "12"]:
                    return _completed(args, 0, json.dumps({"headRefOid": new_l2}))
                if args[:2] == ["pr", "edit"]:
                    return _completed(args, 0, "")
                if args[:2] == ["stack", "link"]:
                    link_called["called"] = True
                    return _completed(args, 0, "")
                if args[:1] == ["api"] and args[1].endswith("stacks?pull_request=10"):
                    return _completed(args, 0, "[]")
                if args[:1] == ["api"] and "stacks?pull_request=11" in args[1]:
                    return _completed(
                        args,
                        0,
                        json.dumps([{"pull_requests": [{"number": 10}, {"number": 11}, {"number": 12}]}]),
                    )
                return _completed(args, 1, "", f"unexpected: {args}")

            res = run_release(
                work,
                "feat/l1",
                "feat/l0",
                new_l1,
                draft_file,
                trunk="main",
                target_is_layer=True,
                leases={"feat/l1": old_l1, "feat/l2": old_l2},
                upper_prs={"feat/l2": 12},
                unmerged_prs=[10, 11, 12],
                parent_pr=10,
                gh_runner=fake_gh,
            )
            self.assertEqual(res["status"], "OK", res)
            self.assertTrue(link_called["called"])
            self.assertEqual(_git(work, "ls-remote", "origin", "refs/heads/feat/l1").split()[0], new_l1)
            self.assertEqual(_git(work, "ls-remote", "origin", "refs/heads/feat/l2").split()[0], new_l2)

    def test_newly_created_stacked_pr_resolved_and_included_in_stack_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/l1")
            tip = _commit_file(work, "l1.txt", "v1\n", "l1 commit")
            draft_file = self._write_draft(tmp / "pr-draft.md", tip)

            created = {"done": False}
            link_args_seen: list[list[str]] = []

            def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                if args[:3] == ["pr", "view", "feat/l1"]:
                    if not created["done"]:
                        return _completed(args, 1, "", "no pull requests found")
                    if "--json" in args and "number" in args and args[args.index("--json") + 1] == "number":
                        return _completed(args, 0, json.dumps({"number": 11}))
                    return _completed(
                        args,
                        0,
                        json.dumps(
                            {
                                "number": 11,
                                "state": "OPEN",
                                "baseRefName": "feat/l0",
                                "headRefOid": tip,
                                "isDraft": False,
                                "url": "https://github.com/org/repo/pull/11",
                            }
                        ),
                    )
                if args[:2] == ["pr", "create"]:
                    created["done"] = True
                    return _completed(args, 0, "https://github.com/org/repo/pull/11\n")
                if args[:2] == ["stack", "link"]:
                    link_args_seen.append(args)
                    return _completed(args, 0, "")
                if args[:1] == ["api"] and args[1].endswith("stacks?pull_request=10"):
                    return _completed(args, 0, "[]")
                if args[:1] == ["api"] and "stacks?pull_request=11" in args[1]:
                    return _completed(
                        args,
                        0,
                        json.dumps([{"pull_requests": [{"number": 10}, {"number": 11}]}]),
                    )
                return _completed(args, 1, "", f"unexpected: {args}")

            res = run_release(
                work,
                "feat/l1",
                "feat/l0",
                tip,
                draft_file,
                trunk="main",
                target_is_layer=True,
                unmerged_prs=[10],
                parent_pr=10,
                gh_runner=fake_gh,
            )
            self.assertEqual(res["status"], "OK", res)
            self.assertEqual(link_args_seen, [["stack", "link", "--base", "main", "10", "11"]])

    def test_pre_link_pr_view_failure_halts_with_release_check_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/l1")
            tip = _commit_file(work, "l1.txt", "v1\n", "l1 commit")
            draft_file = self._write_draft(tmp / "pr-draft.md", tip)

            link_called = {"called": False}

            def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
                if args[:3] == ["pr", "view", "feat/l1"]:
                    return _completed(args, 1, "", "gh pr view failed")
                if args[:2] == ["pr", "create"]:
                    return _completed(args, 0, "https://github.com/org/repo/pull/11\n")
                if args[:2] == ["stack", "link"]:
                    link_called["called"] = True
                    return _completed(args, 0, "")
                return _completed(args, 1, "", f"unexpected: {args}")

            res = run_release(
                work,
                "feat/l1",
                "feat/l0",
                tip,
                draft_file,
                trunk="main",
                target_is_layer=True,
                unmerged_prs=[10],
                parent_pr=10,
                gh_runner=fake_gh,
            )
            self.assertEqual(res["status"], "HALT", res)
            self.assertEqual(res["reason"], "release_check_failed")
            self.assertFalse(link_called["called"])

    def _release_stacked(
        self, tmp: Path, *, parent_stack: subprocess.CompletedProcess[str] | None = None, **kwargs: Any
    ) -> tuple[dict[str, Any], list[list[str]], str]:
        """Release feat/l1 (PR 11) onto feat/l0; return the result, gh calls, and remote feat/l1 refs."""
        _, work = _init_repo_with_origin(tmp)
        _git(work, "switch", "-c", "feat/l1")
        tip = _commit_file(work, "l1.txt", "v1\n", "l1 commit")
        draft_file = self._write_draft(tmp / "pr-draft.md", tip)
        calls: list[list[str]] = []

        def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[:2] == ["pr", "view"]:
                if ["pr", "create"] not in [c[:2] for c in calls]:
                    return _completed(args, 1, "", "no pull requests found")
                pr = {
                    "number": 11,
                    "state": "OPEN",
                    "baseRefName": "feat/l0",
                    "headRefOid": tip,
                    "isDraft": False,
                    "url": "https://github.com/org/repo/pull/11",
                }
                return _completed(args, 0, json.dumps(pr))
            if args[:2] in (["pr", "create"], ["stack", "link"]):
                return _completed(args, 0, "")
            if args[:1] == ["api"] and args[1].endswith("stacks?pull_request=10") and parent_stack:
                return parent_stack
            if args[:1] == ["api"] and args[1].endswith("stacks?pull_request=11"):
                prs = [{"number": 9}, {"number": 10}, {"number": 11}]
                return _completed(args, 0, json.dumps([{"number": 22, "pull_requests": prs}]))
            return _completed(args, 1, "", f"unexpected: {args}")

        res = run_release(
            work,
            "feat/l1",
            "feat/l0",
            tip,
            draft_file,
            trunk="main",
            target_is_layer=True,
            gh_runner=fake_gh,
            **kwargs,
        )
        return res, calls, _git(work, "ls-remote", "origin", "refs/heads/feat/l1")

    def test_missing_stack_prs_halts_before_push(self) -> None:
        for kwargs in ({}, {"unmerged_prs": [10]}, {"parent_pr": 10}, {"push_only": True}):
            with self.subTest(kwargs=kwargs), tempfile.TemporaryDirectory() as tmpdir:
                res, calls, remote = self._release_stacked(Path(tmpdir), **kwargs)
                self.assertEqual((res["status"], res.get("reason")), ("HALT", "missing_stack_prs"), res)
                self.assertEqual(remote, "")
                self.assertEqual([c[:2] for c in calls], [["pr", "view"]])

    def test_existing_stack_with_merged_pr_is_extended_by_stack_number(self) -> None:
        prs = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z"}, {"number": 10, "merged_at": None}]
        parent_stack = _completed([], 0, json.dumps([{"number": 22, "pull_requests": prs}]))
        with tempfile.TemporaryDirectory() as tmpdir:
            res, calls, _ = self._release_stacked(
                Path(tmpdir), parent_stack=parent_stack, unmerged_prs=[10], parent_pr=10
            )
        self.assertEqual(res["status"], "OK", res)
        self.assertEqual([c for c in calls if c[0] == "stack"], [["stack", "link", "22", "11"]])

    def test_stack_lookup_failure_halts_without_linking(self) -> None:
        for parent_stack in (
            _completed([], 1, "", "HTTP 500"),
            _completed([], 0, "not json"),
            _completed([], 0, '{"message": "unexpected"}'),
        ):
            with self.subTest(stdout=parent_stack.stdout), tempfile.TemporaryDirectory() as tmpdir:
                res, calls, _ = self._release_stacked(
                    Path(tmpdir), parent_stack=parent_stack, unmerged_prs=[10], parent_pr=10
                )
                self.assertEqual((res["status"], res.get("reason")), ("HALT", "stack_link_failed"), res)
                self.assertEqual([c for c in calls if c[0] == "stack"], [])


class CommentsFetchTests(unittest.TestCase):
    def test_parse_paginated_json_adjacent_and_newline(self) -> None:
        raw = '{"a": 1}{"b": 2}\n\n{"c": 3}\n'
        pages = parse_paginated_json(raw)
        self.assertEqual(pages, [{"a": 1}, {"b": 2}, {"c": 3}])

    def test_fetch_comments_pagination_filtering_reopen_and_atomic_write(self) -> None:
        # Adjacent JSON objects for threads, newline-separated for reviews and comments
        threads_p1 = json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                                "nodes": [
                                    {
                                        "isResolved": True,
                                        "isOutdated": False,
                                        "path": "a.py",
                                        "line": 1,
                                        "originalLine": 1,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": False},
                                            "nodes": [{"author": {"login": "rev1"}, "body": "resolved", "url": "u0"}],
                                        },
                                    },
                                    {
                                        "isResolved": False,
                                        "isOutdated": True,
                                        "path": "src/app.py",
                                        "line": None,
                                        "originalLine": 42,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": True},
                                            "nodes": [
                                                {"author": {"login": "rev1"}, "body": "Fix null check", "url": "https://gh/t1"},
                                                {"author": {"login": "author1"}, "body": "Will check", "url": "https://gh/t1-r"},
                                            ],
                                        },
                                    },
                                ],
                            }
                        }
                    }
                }
            }
        )
        threads_p2 = json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [
                                    {
                                        "isResolved": False,
                                        "isOutdated": False,
                                        "path": "src/self.py",
                                        "line": 5,
                                        "originalLine": 5,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": False},
                                            "nodes": [{"author": {"login": "author1"}, "body": "Self note", "url": "https://gh/self"}],
                                        },
                                    }
                                ],
                            }
                        }
                    }
                }
            }
        )
        reviews_out = json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviews": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [
                                    {"author": {"login": "rev2"}, "state": "COMMENTED", "body": "   ", "url": "u1", "isMinimized": False},
                                    {"author": {"login": "rev2"}, "state": "COMMENTED", "body": "hidden", "url": "u2", "isMinimized": True},
                                    {"author": None, "state": "CHANGES_REQUESTED", "body": "Please add tests", "url": "https://gh/r1", "isMinimized": False},
                                ],
                            }
                        }
                    }
                }
            }
        )
        comments_out = json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "author": {"login": "author1"},
                            "comments": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [
                                    {"author": {"login": "author1"}, "body": "Author top-level note", "url": "https://gh/c-self", "isMinimized": False},
                                    {"author": {"login": "rev3"}, "body": "Looks close!", "url": "https://gh/c1", "isMinimized": False},
                                ],
                            },
                        }
                    }
                }
            }
        )

        def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
            query_arg = next(a for a in args if a.startswith("query="))
            if "reviewThreads" in query_arg:
                return _completed(args, 0, threads_p1 + threads_p2)
            if "reviews(" in query_arg:
                return _completed(args, 0, reviews_out)
            return _completed(args, 0, comments_out)

        with tempfile.TemporaryDirectory() as tmpdir:
            branch_folder = Path(tmpdir) / "branch"
            branch_folder.mkdir()
            replies_file = branch_folder / "replies.md"
            replies_file.write_text("stale replies\n", encoding="utf-8")
            out_file = branch_folder / "comments.md"

            res = fetch_comments(
                tmpdir,
                123,
                output_path=out_file,
                reopen_text="small: also tighten timeout",
                gh_runner=fake_gh,
            )
            self.assertEqual(res["status"], "OK")
            self.assertEqual(res["count"], 4)
            self.assertEqual(res["human_tier"], "small")
            self.assertTrue(res["deleted_replies"])
            self.assertFalse(replies_file.exists())
            self.assertTrue(out_file.is_file())

            text = out_file.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("Human tier: small\n"))
            self.assertIn("Comment 1: thread", text)
            self.assertIn("Location: src/app.py:42", text)
            self.assertIn("Flags: outdated, truncated", text)
            self.assertIn("author1 (PR author):", text)
            self.assertIn("Comment 2: review body", text)
            self.assertIn("Author: [ghost]", text)
            self.assertIn("Comment 3: conversation", text)
            self.assertIn("Comment 4: from the human", text)
            self.assertIn("also tighten timeout", text)
            self.assertNotIn("small: also tighten timeout", text)
            self.assertIn("## PR author comments", text)
            self.assertIn("Self note", text)
            self.assertIn("Author top-level note", text)
            self.assertNotIn("resolved", text)
            self.assertNotIn("hidden", text)

    def test_fetch_comments_empty_writes_nothing(self) -> None:
        empty_threads = json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": []}}}}})
        empty_reviews = json.dumps({"data": {"repository": {"pullRequest": {"reviews": {"nodes": []}}}}})
        empty_comments = json.dumps({"data": {"repository": {"pullRequest": {"author": {"login": "a"}, "comments": {"nodes": []}}}}})

        def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
            query_arg = next(a for a in args if a.startswith("query="))
            if "reviewThreads" in query_arg:
                return _completed(args, 0, empty_threads)
            if "reviews(" in query_arg:
                return _completed(args, 0, empty_reviews)
            return _completed(args, 0, empty_comments)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / "comments.md"
            replies_file = Path(tmpdir) / "replies.md"
            replies_file.write_text("keep me\n", encoding="utf-8")
            res = fetch_comments(tmpdir, 5, output_path=out_file, gh_runner=fake_gh)
            self.assertEqual(res["status"], "NO_COMMENTS")
            self.assertFalse(out_file.exists())
            self.assertTrue(replies_file.exists())

    def test_null_pr_author_does_not_classify_deleted_reviewer_as_pr_author(self) -> None:
        threads = json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [
                                    {
                                        "isResolved": False,
                                        "isOutdated": False,
                                        "path": "src/a.py",
                                        "line": 10,
                                        "originalLine": 10,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": False},
                                            "nodes": [
                                                {"author": None, "body": "Thread from deleted user", "url": "https://gh/t1"}
                                            ],
                                        },
                                    }
                                ],
                            }
                        }
                    }
                }
            }
        )
        reviews = json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviews": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [
                                    {
                                        "author": None,
                                        "body": "Review body from deleted user",
                                        "state": "COMMENTED",
                                        "url": "https://gh/r1",
                                        "isMinimized": False,
                                    }
                                ],
                            }
                        }
                    }
                }
            }
        )
        comments = json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "author": None,
                            "comments": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [
                                    {
                                        "author": None,
                                        "body": "Conversation from deleted user",
                                        "url": "https://gh/c1",
                                        "isMinimized": False,
                                    }
                                ],
                            },
                        }
                    }
                }
            }
        )

        def fake_gh(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
            query_arg = next(a for a in args if a.startswith("query="))
            if "reviewThreads" in query_arg:
                return _completed(args, 0, threads)
            if "reviews(" in query_arg:
                return _completed(args, 0, reviews)
            return _completed(args, 0, comments)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / "comments.md"
            res = fetch_comments(tmpdir, 7, output_path=out_file, gh_runner=fake_gh)
            self.assertEqual(res["status"], "OK", res)
            self.assertEqual(res["count"], 3)
            self.assertEqual(res["pr_author"], "[ghost]")
            self.assertEqual(res["pr_author_comments_count"], 0)
            rendered = out_file.read_text(encoding="utf-8")
            self.assertIn("Thread from deleted user", rendered)
            self.assertIn("Review body from deleted user", rendered)
            self.assertIn("Conversation from deleted user", rendered)


class RestackTests(unittest.TestCase):
    def test_patch_id_comparison(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            base = _git(work, "rev-parse", "HEAD")

            _git(work, "switch", "-c", "b1")
            _commit_file(work, "p.txt", "hello\n", "add p")

            _git(work, "switch", "-c", "b2", base)
            _commit_file(work, "other.txt", "unrelated\n", "unrelated")
            b2_base = _git(work, "rev-parse", "HEAD")
            _commit_file(work, "p.txt", "hello\n", "same patch on different parent")

            cmp_same = compare_patch_ids(work, f"{base}..b1", f"{b2_base}..b2")
            self.assertEqual(cmp_same["status"], "OK")
            self.assertTrue(cmp_same["match"])

            _commit_file(work, "p.txt", "changed\n", "alter p")
            cmp_diff = compare_patch_ids(work, f"{base}..b1", f"{b2_base}..b2")
            self.assertEqual(cmp_diff["status"], "MISMATCH")
            self.assertFalse(cmp_diff["match"])

            cmp_empty = compare_patch_ids(work, f"{base}..{base}", f"{b2_base}..{b2_base}")
            self.assertEqual(cmp_empty["status"], "OK")
            self.assertEqual(cmp_empty["local_patch_ids"], [])

    def test_compute_patch_ids_rejects_empty_or_option_like_range(self) -> None:
        called = False

        def fail_if_called(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
            nonlocal called
            called = True
            return _completed(args, 0, "")

        for bad_range in ("", "   ", "--output=evil", " -n"):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_range!r}"):
                compute_patch_ids(".", bad_range, git_runner=fail_if_called)
        self.assertFalse(called)

    def test_squash_merge_restack_with_stale_trunk_worktree_and_external_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            origin, work_main = _init_repo_with_origin(tmp)
            work = tmp / "work-stack"
            _git(work_main, "worktree", "add", "-b", "feat/l0", str(work), "main")

            # L0 (2 commits)
            _commit_file(work, "l0_a.txt", "l0 a\n", "l0 commit 1")
            l0_tip = _commit_file(work, "l0_b.txt", "l0 b\n", "l0 commit 2")
            _git(work, "push", "-u", "origin", "feat/l0")

            # L1 (1 commit)
            _git(work, "switch", "-c", "feat/l1")
            l1_orig = _commit_file(work, "l1.txt", "l1 content\n", "l1 commit")
            _git(work, "push", "-u", "origin", "feat/l1")

            # L2 (1 commit)
            _git(work, "switch", "-c", "feat/l2")
            l2_orig = _commit_file(work, "l2.txt", "l2 content\n", "l2 commit")
            _git(work, "push", "-u", "origin", "feat/l2")

            # Squash-merge L0 into origin/main from a separate clone, plus another upstream commit
            pusher = tmp / "pusher"
            _git(tmp, "clone", str(origin), str(pusher))
            _git(pusher, "config", "user.name", "Merger")
            _git(pusher, "config", "user.email", "merger@example.com")
            (pusher / "l0_a.txt").write_text("l0 a\n", encoding="utf-8")
            (pusher / "l0_b.txt").write_text("l0 b\n", encoding="utf-8")
            _git(pusher, "add", "l0_a.txt", "l0_b.txt")
            _git(pusher, "commit", "-m", "feat: l0 (#1) squash merged")
            _commit_file(pusher, "upstream_other.txt", "other\n", "unrelated main commit")
            _git(pusher, "push", "origin", "main")
            origin_main_sha = _git(pusher, "rev-parse", "HEAD")

            # Local main in work_main is still behind origin/main!
            snap_file = tmp / "restack-snapshot.json"
            res = restack_layers(
                work,
                ["feat/l1", "feat/l2"],
                "main",
                old_base_sha=l0_tip,
                squash_merged_onto_trunk=True,
                snapshot_path=snap_file,
            )
            self.assertEqual(res["status"], "OK", res)
            self.assertTrue(res["local_trunk_behind"])
            self.assertTrue(snap_file.is_file())
            self.assertEqual(_git(work, "branch", "--show-current"), "feat/l2")

            # Verify L1 is directly on origin/main (1 commit) and L2 is directly on L1 (1 commit)
            l1_commits = _git(work, "rev-list", f"{origin_main_sha}..feat/l1").splitlines()
            l2_commits = _git(work, "rev-list", "feat/l1..feat/l2").splitlines()
            self.assertEqual(len(l1_commits), 1)
            self.assertEqual(len(l2_commits), 1)
            self.assertEqual((work / "l1.txt").read_text(encoding="utf-8"), "l1 content\n")
            self.assertEqual((work / "l2.txt").read_text(encoding="utf-8"), "l2 content\n")

            # External rollback (e.g., upper-check failed) restores exact pre-rebase SHAs
            rb = rollback_refs(work, snap_file)
            self.assertEqual(rb["status"], "ROLLED_BACK")
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l1"), l1_orig)
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l2"), l2_orig)

    def test_conflict_in_upper_layer_rolls_back_all_layers(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/l0")
            _commit_file(work, "shared.txt", "base line\n", "l0 base")
            old_l0 = _git(work, "rev-parse", "HEAD")
            _git(work, "push", "-u", "origin", "feat/l0")

            _git(work, "switch", "-c", "feat/l1")
            l1_orig = _commit_file(work, "l1_only.txt", "ok\n", "l1 commit")
            _git(work, "push", "-u", "origin", "feat/l1")

            _git(work, "switch", "-c", "feat/l2")
            l2_orig = _commit_file(work, "shared.txt", "l2 edit\n", "l2 conflicting edit")
            _git(work, "push", "-u", "origin", "feat/l2")

            # Advance l0 with a conflicting edit to shared.txt
            _git(work, "switch", "feat/l0")
            l0_new = _commit_file(work, "shared.txt", "l0 new edit\n", "l0 conflicting edit")

            snap_file = tmp / "conflict-snap.json"
            res = restack_layers(
                work,
                ["feat/l1", "feat/l2"],
                "main",
                base_layer="feat/l0",
                old_base_sha=old_l0,
                approved_sha=l0_new,
                snapshot_path=snap_file,
            )
            self.assertEqual(res["status"], "HALT")
            self.assertEqual(res["reason"], "rebase_conflict")
            self.assertEqual(res["layer"], "feat/l2")
            self.assertIn("shared.txt", res["conflicted_files"])
            self.assertTrue(res["rolled_back"])
            # Both L1 and L2 are restored to exact pre-rebase SHAs and original branch is restored
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l0"), l0_new)
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l1"), l1_orig)
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l2"), l2_orig)
            self.assertEqual(_git(work, "branch", "--show-current"), "feat/l0")

    def test_patch_id_mismatch_triggers_automatic_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/l1")
            old_l1 = _commit_file(work, "dup.txt", "base\n", "l1 base")
            _git(work, "push", "-u", "origin", "feat/l1")

            _git(work, "switch", "-c", "feat/l2")
            l2_orig = _commit_file(work, "dup.txt", "target\n", "l2 change")
            _git(work, "push", "-u", "origin", "feat/l2")

            # Make l1 already introduce the exact same change as l2 so rebasing l2 drops the commit
            # (silently changing l1..l2 patch-ids from [id] to [] while origin/l1..origin/l2 still has [id]).
            _git(work, "switch", "feat/l1")
            l1_new = _commit_file(work, "dup.txt", "target\n", "l1 absorbs l2 change")

            snap_file = tmp / "patchid-snap.json"
            res = restack_layers(
                work,
                ["feat/l2"],
                "main",
                base_layer="feat/l1",
                old_base_sha=old_l1,
                approved_sha=l1_new,
                snapshot_path=snap_file,
            )
            self.assertEqual(res["status"], "HALT")
            self.assertEqual(res["reason"], "patch_id_mismatch")
            self.assertTrue(res["rolled_back"])
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l2"), l2_orig)
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l1"), l1_new)

    def test_review_round_restack_preserves_approved_sha_and_returns_leases(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            _git(work, "switch", "-c", "feat/l1")
            old_l1 = _commit_file(work, "l1.txt", "v1\n", "l1 v1")
            _git(work, "push", "-u", "origin", "feat/l1")

            _git(work, "switch", "-c", "feat/l2")
            old_l2 = _commit_file(work, "l2.txt", "v1\n", "l2 v1")
            _git(work, "push", "-u", "origin", "feat/l2")

            _git(work, "switch", "feat/l1")
            new_l1 = _commit_file(work, "l1_fix.txt", "fix\n", "l1 review fix")

            snap_file = tmp / "review-snap.json"
            res = restack_layers(
                work,
                ["feat/l2"],
                "main",
                base_layer="feat/l1",
                approved_sha=new_l1,
                snapshot_path=snap_file,
            )
            self.assertEqual(res["status"], "OK", res)
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/l1"), new_l1)
            self.assertEqual(res["leases"], {"feat/l1": old_l1, "feat/l2": old_l2})
            self.assertNotEqual(res["new_tips"]["feat/l2"], old_l2)


class GitPrCLISubprocessTests(unittest.TestCase):
    def _run_ctl(self, *args: str, cwd: Path | None = None) -> tuple[int, dict[str, Any]]:
        res = subprocess.run(
            [sys.executable, str(CTL_PATH), *args],
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            payload = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"ctl.py did not emit JSON (rc={res.returncode}):\nstdout={res.stdout}\nstderr={res.stderr}"
            ) from exc
        return res.returncode, payload

    def test_cli_subcommands_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)

            # 1. branch fresh-trunk & branch create
            rc, ft = self._run_ctl("--worktree", str(work), "branch", "fresh-trunk", "--trunk", "main")
            self.assertEqual(rc, 0)
            self.assertEqual(ft["status"], "OK")

            rc, cb = self._run_ctl(
                "--worktree", str(work), "branch", "create", "--branch", "feat/cli-l1", "--trunk", "main"
            )
            self.assertEqual(rc, 0)
            self.assertEqual(cb["status"], "OK")

            l1_sha = _commit_file(work, "cli1.txt", "1\n", "cli l1")
            _git(work, "push", "-u", "origin", "feat/cli-l1")

            # 2. draft lint (PASS and FAIL both exit 0 with structured status)
            draft_file = tmp / "pr-draft.md"
            draft_file.write_text(
                f"Branch tip: {l1_sha}\nMissing links: none\nTitle: feat: cli\n\n## Why\nGood.\n\n## What\n- Add cli\n",
                encoding="utf-8",
            )
            rc, dl_pass = self._run_ctl(
                "--worktree", str(work), "draft", "lint", "--draft-file", str(draft_file), "--approved-sha", l1_sha
            )
            self.assertEqual(rc, 0)
            self.assertEqual(dl_pass["status"], "PASS")

            draft_file.write_text(
                f"Branch tip: {l1_sha}\nMissing links: none\nTitle: feat: cli\n\n## Why\nThis is unverified.\n\n## What\n- Add cli\n",
                encoding="utf-8",
            )
            rc, dl_fail = self._run_ctl(
                "--worktree", str(work), "draft", "lint", "--draft-file", str(draft_file), "--approved-sha", l1_sha
            )
            self.assertEqual(rc, 0)
            self.assertEqual(dl_fail["status"], "FAIL")

            # 3. restack snapshot, patch-ids, run, and rollback
            _git(work, "switch", "-c", "feat/cli-l2")
            l2_orig = _commit_file(work, "cli2.txt", "2\n", "cli l2")
            _git(work, "push", "-u", "origin", "feat/cli-l2")
            _git(work, "switch", "feat/cli-l1")
            l1_new = _commit_file(work, "cli1_b.txt", "1b\n", "cli l1 fix")

            snap_file = tmp / "cli-snap.json"
            rc, sn = self._run_ctl(
                "--worktree", str(work),
                "restack", "snapshot",
                "--branch", "feat/cli-l1",
                "--branch", "feat/cli-l2",
                "--snapshot-file", str(snap_file),
            )
            self.assertEqual(rc, 0)
            self.assertEqual(sn["status"], "OK")

            rc, rr = self._run_ctl(
                "--worktree", str(work),
                "restack", "run",
                "--trunk", "main",
                "--base-layer", "feat/cli-l1",
                "--layer", "feat/cli-l2",
                "--approved-sha", l1_new,
                "--snapshot-file", str(snap_file),
            )
            self.assertEqual(rc, 0, rr)
            self.assertEqual(rr["status"], "OK")

            rc, pids = self._run_ctl(
                "--worktree", str(work),
                "restack", "patch-ids",
                "--range-a", "feat/cli-l1..feat/cli-l2",
                "--range-b", "origin/feat/cli-l1..origin/feat/cli-l2",
            )
            self.assertEqual(rc, 0)
            self.assertEqual(pids["status"], "OK")

            rc, rb = self._run_ctl(
                "--worktree", str(work),
                "restack", "rollback",
                "--snapshot-file", str(snap_file),
            )
            self.assertEqual(rc, 0)
            self.assertEqual(rb["status"], "ROLLED_BACK")
            self.assertEqual(_git(work, "rev-parse", "refs/heads/feat/cli-l2"), l2_orig)

            # 4. Dirty worktree exits with EXIT_HALT (3)
            (work / "dirty.txt").write_text("x\n", encoding="utf-8")
            rc, halt_res = self._run_ctl(
                "--worktree", str(work), "branch", "create", "--branch", "feat/dirty", "--trunk", "main"
            )
            self.assertEqual(rc, 3)
            self.assertEqual(halt_res["status"], "HALT")

    def test_draft_lint_accepts_base_sha_and_enforces_bullet_list_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, work = _init_repo_with_origin(tmp)
            base = _git(work, "rev-parse", "HEAD")
            _git(work, "switch", "-c", "feat/many-cli-files")
            tip = _commit_file(work, "f1.txt", "1\n", "add file")

            twelve_bullets = "\n".join(f"- bullet {i}" for i in range(1, 13))
            draft_file = tmp / "pr-draft.md"
            draft_file.write_text(
                f"Branch tip: {tip}\nMissing links: none\nTitle: feat: many files\n\n"
                f"## Changes\n{twelve_bullets}\n",
                encoding="utf-8",
            )
            rc, payload = self._run_ctl(
                "draft",
                "lint",
                "--draft-file",
                str(draft_file),
                "--base-sha",
                base,
                "--approved-sha",
                tip,
                cwd=work,
            )
            self.assertEqual(rc, 0, payload)
            self.assertEqual(payload["status"], "PASS", payload)

            thirteen_bullets = "\n".join(f"- bullet {i}" for i in range(1, 14))
            draft_file.write_text(
                f"Branch tip: {tip}\nMissing links: none\nTitle: feat: too many bullets\n\n"
                f"## Changes\n{thirteen_bullets}\n",
                encoding="utf-8",
            )
            rc_fail, payload_fail = self._run_ctl(
                "draft",
                "lint",
                "--draft-file",
                str(draft_file),
                "--base-sha",
                base,
                "--approved-sha",
                tip,
                cwd=work,
            )
            self.assertEqual(rc_fail, 0, payload_fail)
            self.assertEqual(payload_fail["status"], "FAIL", payload_fail)
            self.assertTrue(
                any("Check 3 (Bounds)" in f and "cap 12" in f for f in payload_fail["failures"]),
                payload_fail["failures"],
            )


if __name__ == "__main__":
    unittest.main()
