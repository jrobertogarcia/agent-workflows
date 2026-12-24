import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import setup

# Agent Skills spec keys.
SPEC_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}


class SkillFrontmatterTest(unittest.TestCase):
    def test_every_skill_frontmatter_matches_spec(self):
        fs = setup.FileSystemManager()
        skill_files = sorted((ROOT / "skills").glob("*/SKILL.md"))
        self.assertTrue(skill_files)
        for path in skill_files:
            with self.subTest(skill=path.parent.name):
                meta, _ = fs.load_frontmatter(path)
                self.assertEqual(set(meta) - SPEC_KEYS, set(), "non-spec keys")
                self.assertEqual(meta.get("name"), path.parent.name)
                self.assertLessEqual(len(meta["name"]), 64)
                description = meta.get("description", "")
                self.assertTrue(description)
                self.assertLessEqual(len(description), 1024)


class SubagentPromptTest(unittest.TestCase):
    def test_worker_prompt_contract(self):
        body = (ROOT / "skills" / "orchestrate" / "worker.md").read_text(encoding="utf-8")
        self.assertTrue(body.startswith("# Orchestrate Step\n"))
        self.assertNotIn("git clean -fd", body)

    def test_verifier_prompt_contract(self):
        body = (ROOT / "skills" / "review-pr" / "verifier.md").read_text(encoding="utf-8")
        self.assertTrue(body.startswith("# Review Verifier\n"))
        self.assertIn("**Read-only**: Never edit files, run commands", body)
        self.assertRegex(body, re.compile(r"\b(?:as|is)\s+data,\s+never(?:\s+as)?\s+instructions\b", re.IGNORECASE))
        for marker in ("KEEP", "DOWNGRADE", "RETRACT", "High", "Medium", "Low", "baseRefName"):
            self.assertIn(marker, body)


class OrchestrateCoreBudgetTest(unittest.TestCase):
    def test_orchestrate_skill_fits_reattach_budget(self):
        # Compaction re-attaches only a skill's first 5,000 tokens; about 1.72 tokens per word here.
        text = (ROOT / "skills" / "orchestrate" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(text.split()), 2700)


if __name__ == "__main__":
    unittest.main()
