import re
import unittest
from pathlib import Path

from tests.skill_frontmatter import parse_skill

ROOT = Path(__file__).resolve().parent.parent

# Agent Skills spec keys.
SPEC_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}


class SkillFrontmatterTest(unittest.TestCase):
    def test_every_skill_frontmatter_matches_spec(self):
        skill_files = sorted((ROOT / "skills").glob("*/SKILL.md"))
        self.assertTrue(skill_files)
        for path in skill_files:
            with self.subTest(skill=path.parent.name):
                meta, _ = parse_skill(path.read_text(encoding="utf-8"))
                self.assertEqual(set(meta) - SPEC_KEYS, set(), "non-spec keys")
                self.assertEqual(meta.get("name"), path.parent.name)
                self.assertLessEqual(len(meta["name"]), 64)
                description = meta.get("description", "")
                self.assertTrue(description)
                self.assertLessEqual(len(description), 1024)


class StrictParserTest(unittest.TestCase):
    def test_accepts_plain_and_double_quoted_values(self):
        text = '---\nname: demo\ndescription: "Do it: \\"now\\" # really"\n---\n\n# Demo\n'
        self.assertEqual(
            parse_skill(text), ({"name": "demo", "description": 'Do it: "now" # really'}, "\n# Demo\n")
        )

    def test_rejects_anything_outside_the_subset(self):
        close_out = (ROOT / "skills" / "close-out" / "SKILL.md").read_text(encoding="utf-8")
        unquoted_close_out = close_out.split("\n")[2].replace('"', "")
        cases = {
            "unquoted close-out": unquoted_close_out,
            "comment in plain value": "description: a #b",
            "trailing colon": "description: a:",
            "flow sequence": "description: [a, b]",
            "alias": "description: *a",
            "reserved indicator": "description: @a",
            "single quotes": "description: 'a'",
            "unterminated quote": 'description: "a',
            "text after quote": 'description: "a" b',
            "tab": "description: a\tb",
            "empty value": "description:",
            "nested key": "  description: a",
            "duplicate key": "description: a\ndescription: b",
        }
        for label, line in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                parse_skill(f"---\n{line}\n---\n")
        for label, text in {
            "missing opening": "name: demo\n---\n",
            "missing closing": "---\nname: demo\n",
        }.items():
            with self.subTest(label), self.assertRaises(ValueError):
                parse_skill(text)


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
