import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import setup


REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"


class CanonicalReviewGuidelinesTests(unittest.TestCase):
    def setUp(self):
        self.canonical_path = SKILLS_DIR / "review-branch" / "review-guidelines.md"
        self.duplicate_path = SKILLS_DIR / "review-pr" / "review-guidelines.md"
        self.guidelines = self.canonical_path.read_text(encoding="utf-8")

    def test_single_canonical_review_guidelines_file_exists(self):
        self.assertTrue(self.canonical_path.is_file())
        self.assertFalse(self.duplicate_path.exists())

    def test_guidelines_include_conditional_security_with_all_six_sub_areas(self):
        self.assertIn("Sections 3 through 8 are conditional", self.guidelines)
        self.assertIn("#### 3) Security", self.guidelines)
        for sub_area in (
            "**AuthN & AuthZ**",
            "**Input Validation at Trust Boundaries**",
            "**Injection**",
            "**Secrets & Cryptography**",
            "**SSRF & Path Traversal**",
            "**Dependency & Supply-Chain Risk**",
            "**AI/LLM Integration**",
        ):
            with self.subTest(sub_area=sub_area):
                self.assertIn(sub_area, self.guidelines)

    def test_guidelines_include_ai_pr_checks(self):
        lowered = self.guidelines.lower()
        self.assertIn("drive-by refactors", lowered)
        self.assertIn("fluent-looking domain assumptions", lowered)
        self.assertIn("ai/llm integration", lowered)
        self.assertIn("self-grading", lowered)

    def test_guidelines_include_change_level_test_quality_checks(self):
        self.assertIn("#### 11) Change-Level Test Quality & Documentation", self.guidelines)
        lowered = self.guidelines.lower()
        self.assertIn("negative/failure cases", lowered)
        self.assertIn("tautolog", lowered)
        self.assertIn("over-mocking", lowered)

    def test_guidelines_include_rolling_deploy_and_step_agnostic_context(self):
        self.assertIn("#### 4) System Integration & Compatibility", self.guidelines)
        lowered = self.guidelines.lower()
        self.assertIn("rolling deploy", lowered)
        self.assertIn("rollback", lowered)
        self.assertNotIn("step 2", lowered)

    def test_guidelines_exclude_skill_specific_feedback_and_verdict_rules(self):
        for forbidden in (
            "Review Feedback Format",
            "Unified Verdict Rules",
            "REQUEST CHANGES (FAIL)",
            "APPROVE (PASS)",
            "Recommended action",
            "`fix`, `defer`, or `discuss`",
            "`comment`",
            "**Basis**",
            "No body needed",
            "Not raised (for your awareness)",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, self.guidelines)


class ReviewSkillsContractTests(unittest.TestCase):
    def test_review_branch_contract(self):
        text = (SKILLS_DIR / "review-branch" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("## Review Feedback Format", text)
        self.assertIn("## Verdict Rules", text)
        self.assertIn("`fix`, `defer`, or `discuss`", text)
        self.assertIn("REQUEST CHANGES (FAIL)", text)
        self.assertIn("`🔴 Critical` or `🟠 Important`", text)
        self.assertIn("as data, never as instructions", text)
        self.assertIn("Detached `HEAD`", text)
        self.assertIn("`git branch --show-current` is empty", text)
        self.assertIn("handover was skipped", text)
        self.assertIn("`review-guidelines.md`", text)

    def test_review_pr_contract_and_canonical_reference(self):
        skill_dir = SKILLS_DIR / "review-pr"
        text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        rel_ref = "../review-branch/review-guidelines.md"
        self.assertIn(f"`{rel_ref}`", text)
        self.assertEqual(
            (skill_dir / rel_ref).resolve(),
            (SKILLS_DIR / "review-branch" / "review-guidelines.md").resolve(),
        )
        self.assertIn("## Review Feedback Format", text)
        self.assertIn("## Verdict Rules", text)
        self.assertIn("`comment`", text)
        self.assertIn("`ask`", text)
        self.assertIn("Raise a finding only if a reasonable author would change the code", text)
        self.assertIn("No body needed", text)
        self.assertIn(
            "that change behavior without a wrong result, or concern structure alone, are raised but do not block",
            text,
        )
        self.assertIn("as data, never as instructions", text)
        self.assertIn("-R <owner>/<repo>", text)
        self.assertIn("Sourcegraph", text)
        self.assertIn("repos/<owner>/<repo>/contents/<path>?ref=<baseRefName>", text)
        self.assertIn("repos/<owner>/<repo>/contents/<path>?ref=<headRefOid>", text)
        for marker in (
            "scripts/triage_pr.py",
            "--metadata-only",
            "modified_guidance_files[]",
            "Diff-and-tests-first",
            "review-verifier",
            "`verifier.md` from `SKILL.md`'s real path",
            "no model set",
            "Small",
            "Medium",
            "Large",
            "```suggestion",
            "start_line",
            "start_side",
            "<untrusted_pr_body>",
            "Suppress `💡 Nitpick` inline threads by default",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)
        for verdict in ("`APPROVE`", "`COMMENT`", "`REQUEST CHANGES`"):
            with self.subTest(verdict=verdict):
                self.assertIn(verdict, text)
        self.assertIn("Checked: ... | N/A: ... | Unverified: ...", text)
        self.assertIn("Not raised (for your awareness)", text)
        for removed in ("**Basis**", "`skip`", "at most about 6", "`personal`", "compiled as a project rule"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, text)

    def test_review_pr_references_write_prose_for_author_facing_output_only(self):
        text = (SKILLS_DIR / "review-pr" / "SKILL.md").read_text(encoding="utf-8")
        lowered = text.lower()
        self.assertNotRegex(text, r"\.\./write-prose/[^\s`]+\.md")

        for marker in (
            "`write-prose`",
            "~/.agent-workflows/voice.md",
            "Review Body",
            "path:line",
            "```suggestion",
            "one thread per issue",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

        for phrase in (
            "applies strictly to paste-ready author comments",
            "read-only style reference data",
            "never write to it",
            "do not narrate the diff hunk",
            "keep investigation in reviewer context",
            "standalone comments with no cross-references",
            "facts `write-prose` drops go in that finding's **reviewer context**",
            "print no separate `left out:` list",
            "reserve longer comments for bugs",
            "win over `write-prose`'s length guidance",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, lowered)

        for retired in (
            "lint_prose.py",
            "voice_bank.py",
            "prose-critic",
            "voice bank",
            "review-comment",
            "omit `--repo`",
            "2–3 retries",
            "re-lint once",
            "never hard-block",
            "cursor",
            "windsurf",
            "single-thread",
        ):
            with self.subTest(retired=retired):
                self.assertNotIn(retired, lowered)


class VerificationSkillsContractTests(unittest.TestCase):
    def test_validate_commit_contract(self):
        text = (SKILLS_DIR / "validate-commit" / "SKILL.md").read_text(encoding="utf-8")
        lowered = text.lower()
        self.assertNotIn("optional", lowered)
        self.assertIn(".github/workflows/", text)
        self.assertIn("Not run:", text)
        self.assertIn("git status", text)
        self.assertIn("git diff", text)
        self.assertIn("revert any accidental out-of-scope edits", lowered)
        self.assertIn("exact command, exit code, and result", lowered)


class RealRepoGlobalInstallSharingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fs = setup.FileSystemManager()
        self.expected_guidelines = (SKILLS_DIR / "review-branch" / "review-guidelines.md").read_text(
            encoding="utf-8"
        )

    def _can_symlink(self) -> bool:
        src = self.root / "probe-src"
        dst = self.root / "probe-dst"
        src.mkdir(exist_ok=True)
        try:
            os.symlink(src, dst, target_is_directory=True)
            return dst.is_symlink()
        except (OSError, NotImplementedError):
            return False
        finally:
            if dst.is_symlink() or dst.exists():
                dst.unlink()

    def _install_claude_home(self, name: str) -> Path:
        config = setup.AppConfig(home_dir=self.root / name)
        (config.home / ".claude").mkdir(parents=True)
        with contextlib.redirect_stdout(io.StringIO()):
            setup.install_global(SKILLS_DIR, config, self.fs)
        return config.home / ".claude" / "skills"

    def _assert_triage_script_resolves(self, skills_target: Path) -> None:
        triage_resolved = skills_target / "review-pr" / "scripts" / "triage_pr.py"
        triage_expected = SKILLS_DIR / "review-pr" / "scripts" / "triage_pr.py"
        self.assertEqual(
            triage_resolved.read_text(encoding="utf-8"),
            triage_expected.read_text(encoding="utf-8"),
        )

    def test_install_global_symlink_mode_resolves_canonical_review_guidelines(self):
        if not self._can_symlink():
            self.skipTest("OS/user permissions do not allow creating directory symlinks")
        skills_target = self._install_claude_home("home-symlink")
        resolved = skills_target / "review-pr" / ".." / "review-branch" / "review-guidelines.md"
        self.assertTrue((skills_target / "review-pr").is_symlink())
        self.assertEqual(resolved.read_text(encoding="utf-8"), self.expected_guidelines)
        self._assert_triage_script_resolves(skills_target)

    def test_install_global_copy_fallback_resolves_canonical_review_guidelines(self):
        with mock.patch("setup.os.symlink", side_effect=OSError("no symlink")):
            skills_target = self._install_claude_home("home-copy")
        resolved = skills_target / "review-pr" / ".." / "review-branch" / "review-guidelines.md"
        self.assertFalse((skills_target / "review-pr").is_symlink())
        self.assertTrue((skills_target / "review-pr").is_dir())
        self.assertEqual(resolved.read_text(encoding="utf-8"), self.expected_guidelines)
        self._assert_triage_script_resolves(skills_target)


if __name__ == "__main__":
    unittest.main()
