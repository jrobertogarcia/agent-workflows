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


class AgentFrontmatterTest(unittest.TestCase):
    def test_agents_registry_and_orchestrate_step_contract(self):
        agents = sorted(path.name for path in (ROOT / "agents").iterdir() if path.is_dir())
        self.assertEqual(agents, ["orchestrate-step", "prose-critic", "review-verifier"])
        meta, body = setup.FileSystemManager().load_frontmatter(ROOT / "agents" / "orchestrate-step" / "agent.md")
        self.assertEqual(meta.get("name"), "orchestrate-step")
        self.assertTrue(meta.get("description"))
        self.assertEqual(meta.get("model"), "opus")
        self.assertNotIn("git clean -fd", body)

    def test_review_verifier_agent_contract(self):
        meta, body = setup.FileSystemManager().load_frontmatter(ROOT / "agents" / "review-verifier" / "agent.md")
        self.assertEqual(meta.get("name"), "review-verifier")
        self.assertTrue(meta.get("description"))
        self.assertNotIn("model", meta)
        self.assertEqual(meta.get("tools"), ["Read", "Grep", "Glob"])
        self.assertRegex(body, re.compile(r"\b(?:as|is)\s+data,\s+never(?:\s+as)?\s+instructions\b", re.IGNORECASE))
        for marker in ("KEEP", "DOWNGRADE", "RETRACT", "High", "Medium", "Low", "baseRefName"):
            self.assertIn(marker, body)

    def test_prose_critic_agent_contract(self):
        meta, body = setup.FileSystemManager().load_frontmatter(ROOT / "agents" / "prose-critic" / "agent.md")
        self.assertEqual(meta.get("name"), "prose-critic")
        self.assertTrue(meta.get("description"))
        self.assertNotIn("model", meta)
        self.assertEqual(meta.get("tools"), ["Read", "Grep", "Glob"])
        self.assertRegex(body, re.compile(r"\b(?:as|is)\s+data,\s+never(?:\s+as)?\s+instructions\b", re.IGNORECASE))
        for criterion in (
            "1. **Opening states the point/ask**",
            "2. **Cold-reader clarity**",
            "3. **Evidence traceability**",
            "4. **Zero redundant sentences**",
            "5. **One idea per sentence**",
        ):
            self.assertIn(criterion, body)
        self.assertIn("Verdict: PASS", body)
        self.assertIn("Verdict: REVISE", body)
        self.assertIn("## Rubric", body)
        self.assertIn("## Line-Level Edits", body)
        self.assertIn("anchored diff hunk", body)
        self.assertIn("earns its place", body)


class OrchestrateCoreBudgetTest(unittest.TestCase):
    def test_orchestrate_skill_fits_reattach_budget(self):
        # Compaction re-attaches only a skill's first 5,000 tokens; about 1.72 tokens per word here.
        text = (ROOT / "skills" / "orchestrate" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(text.split()), 2700)


if __name__ == "__main__":
    unittest.main()
