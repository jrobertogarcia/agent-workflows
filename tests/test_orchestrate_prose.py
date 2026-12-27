"""Contract, word-budget, link, CLI-parity, and hook tests for orchestrate prose."""

from __future__ import annotations

import argparse
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORCHESTRATE_DIR = ROOT / "skills" / "orchestrate"
SKILL_MD = ORCHESTRATE_DIR / "SKILL.md"
REFS_DIR = ORCHESTRATE_DIR / "references"
HOOKS_DIR = ORCHESTRATE_DIR / "hooks"
SCRIPTS_DIR = ORCHESTRATE_DIR / "scripts"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ctl  # noqa: E402

KNOWN_REFS = {
    "boot",
    "dispatch",
    "touchpoints",
    "operations",
    "watch",
}


def _all_prose_files() -> list[Path]:
    return [SKILL_MD, *sorted(REFS_DIR.glob("*.md"))]


def _extract_parser_commands(parser: argparse.ArgumentParser) -> dict[str, set[str]]:
    """Return {command: set_of_subcommands} from ctl.build_parser()."""
    commands: dict[str, set[str]] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for cmd_name, subparser in action.choices.items():
                subcmds: set[str] = set()
                for sub_action in subparser._actions:
                    if isinstance(sub_action, argparse._SubParsersAction):
                        subcmds.update(sub_action.choices.keys())
                commands[cmd_name] = subcmds
    return commands


class OrchestrateWordBudgetTests(unittest.TestCase):
    def test_total_prose_cut_at_least_40_percent(self) -> None:
        total_words = sum(len(p.read_text(encoding="utf-8").split()) for p in _all_prose_files())
        # Baseline before Layer 5 was 15,432 words; 40% cut ceiling is 9,259.
        self.assertLessEqual(total_words, 9259, f"Total orchestrate prose is {total_words} words (> 9,259)")

    def test_skill_md_within_target_budget(self) -> None:
        words = len(SKILL_MD.read_text(encoding="utf-8").split())
        self.assertLessEqual(words, 2000, f"SKILL.md is {words} words (> 2,000)")


class OrchestrateReferenceIntegrityTests(unittest.TestCase):
    def test_every_reference_file_is_linked_from_skill_md(self) -> None:
        skill_text = SKILL_MD.read_text(encoding="utf-8")
        ref_stems = {p.stem for p in REFS_DIR.glob("*.md")}
        self.assertEqual(ref_stems, KNOWN_REFS)
        for stem in sorted(ref_stems):
            with self.subTest(ref=stem):
                self.assertIn(f"<{stem}>", skill_text)

    def test_every_known_ref_token_resolves_to_existing_file(self) -> None:
        pattern = re.compile(r"<(" + "|".join(re.escape(r) for r in sorted(KNOWN_REFS)) + r")>")
        for path in _all_prose_files():
            text = path.read_text(encoding="utf-8")
            for match in pattern.finditer(text):
                ref_name = match.group(1)
                target = REFS_DIR / f"{ref_name}.md"
                self.assertTrue(target.is_file(), f"{path.name} references missing <{ref_name}>")


class OrchestrateCliParityTests(unittest.TestCase):
    def test_all_ctl_invocations_match_ctl_parser(self) -> None:
        valid_cmds = _extract_parser_commands(ctl.build_parser())
        invocations_checked = 0
        # Match `<ctl> <cmd> [<subcmd>]` or `ctl.py <cmd> [<subcmd>]`
        pattern = re.compile(r"(?:<ctl>|ctl\.py)\s+([a-z][a-z0-9-]*)(?:\s+([a-z][a-z0-9|-]*))?")

        files_to_scan = [*_all_prose_files(), HOOKS_DIR / "claude-settings.json", HOOKS_DIR / "README.md"]
        for path in files_to_scan:
            text = path.read_text(encoding="utf-8")
            for match in pattern.finditer(text):
                cmd = match.group(1)
                raw_sub = match.group(2)
                with self.subTest(file=path.name, cmd=cmd, subcmd=raw_sub):
                    self.assertIn(cmd, valid_cmds, f"Unknown ctl command {cmd!r} in {path.name}")
                    allowed_subs = valid_cmds[cmd]
                    if allowed_subs and raw_sub is not None:
                        for part in raw_sub.split("|"):
                            self.assertIn(
                                part,
                                allowed_subs,
                                f"Unknown subcommand {part!r} for `ctl.py {cmd}` in {path.name}",
                            )
                invocations_checked += 1

        self.assertGreater(invocations_checked, 20, "Expected to verify >20 ctl invocations")


class OrchestrateContractInvariantsTests(unittest.TestCase):
    def test_no_skill_needs_a_separately_installed_agent(self) -> None:
        for path in (ROOT / "skills").rglob("*"):
            if path.is_file() and path.suffix in {".md", ".json", ".py"}:
                text = path.read_text(encoding="utf-8")
                for forbidden in ("orchestrate-step", "setup.py"):
                    self.assertNotIn(forbidden, text, f"Found {forbidden!r} in {path}")

    def test_dispatch_sets_the_worker_model_on_claude_code(self) -> None:
        dispatch_text = (REFS_DIR / "dispatch.md").read_text(encoding="utf-8")
        self.assertIn('on Claude Code, pass `model: "opus"` on every dispatch', dispatch_text)

    def test_no_three_open_layer_limit_reintroduced(self) -> None:
        forbidden = re.compile(r"\b(?:3|three)\s+open\s+layers\b", re.IGNORECASE)
        for path in _all_prose_files():
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), f"3-open-layer limit reintroduced in {path.name}")

    def test_dispatch_table_and_thin_prose_contracts(self) -> None:
        dispatch_text = (REFS_DIR / "dispatch.md").read_text(encoding="utf-8")
        table_rows: dict[str, str] = {}
        for line in dispatch_text.splitlines():
            m = re.match(r"^\|\s*`([^`]+)`\s*\|", line)
            if m:
                table_rows[m.group(1)] = line

        for excluded in ("branch", "release", "context", "A2", "A2f"):
            self.assertNotIn(excluded, table_rows)
        for required in ("plan", "story", "decompose", "resolve", "A1", "B", "draft", "inventory", "tickets"):
            self.assertIn(required, table_rows)

        # A1 contract parity: requirements.md, resolve.md, plan.md, and Goal/Out of Scope (no file-list locking)
        self.assertIn("requirements.md", table_rows["A1"])
        self.assertIn("resolve.md", table_rows["A1"])
        self.assertIn("plan.md", table_rows["A1"])
        self.assertIn("Goal", table_rows["A1"])
        self.assertIn("Out of Scope", table_rows["A1"])

        # Retired lifecycle artifacts/steps and unattended non-blocking fix passes stay removed
        combined = "\n".join(p.read_text(encoding="utf-8") for p in _all_prose_files())
        for forbidden in (
            "ANALYSIS",
            "context.md",
            "gather-context",
            "non-blocking selection",
            "short fix: non-blocking:",
            "Goal/Changes/listed files",
            "Goal/Changes/files",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, combined)
        self.assertIsNone(re.search(r"\bA2f?\b", combined), "Retired A2/A2f step referenced in orchestrate prose")

    def test_required_control_plane_commands_and_stops_documented(self) -> None:
        combined = "\n".join(p.read_text(encoding="utf-8") for p in _all_prose_files())
        for token in (
            "next",
            "attend",
            "status",
            "archive",
            "lock",
            "budget",
            "loop",
            "near-miss",
            "draft lint",
            "release run",
            "comments fetch",
            "restack",
            "watch scan",
        ):
            with self.subTest(token=token):
                self.assertIn(token, combined)

        boot_text = (REFS_DIR / "boot.md").read_text(encoding="utf-8")
        touchpoints_text = (REFS_DIR / "touchpoints.md").read_text(encoding="utf-8")
        self.assertIn("Not run:", boot_text)
        self.assertIn("FAIL-UNRELATED", boot_text)
        self.assertIn("vacuous resolve failure", boot_text)
        self.assertIn("vacuous resolve failure", touchpoints_text)

    def test_worktree_record_and_target_repo_rules_documented(self) -> None:
        worker = ORCHESTRATE_DIR / "worker.md"
        for path in (SKILL_MD, REFS_DIR / "boot.md", REFS_DIR / "operations.md", worker):
            with self.subTest(file=path.name):
                self.assertIn("worktree.txt", path.read_text(encoding="utf-8"))
        self.assertIn(".claude/rules/", worker.read_text(encoding="utf-8"))
        for path in (*_all_prose_files(), worker):
            with self.subTest(file=path.name):
                self.assertNotIn("worktree remove --force", path.read_text(encoding="utf-8"))

    def test_resolve_open_items_and_review_branch_contracts_updated(self) -> None:
        resolve_skill = (ROOT / "skills" / "resolve-open-items" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("in-thread sequential research", resolve_skill)
        self.assertIn("nested subagent fanout", resolve_skill)

        review_skill = (ROOT / "skills" / "review-branch" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("lightweight read-only targeted verification commands", review_skill)
        self.assertIn("leaving the working tree clean", review_skill)

    def test_claude_hook_template_is_valid_json_with_expected_hooks(self) -> None:
        hook_file = HOOKS_DIR / "claude-settings.json"
        self.assertTrue(hook_file.is_file())
        data = json.loads(hook_file.read_text(encoding="utf-8"))
        self.assertIn("hooks", data)
        self.assertIn("PreToolUse", data["hooks"])
        self.assertIn("PostCompact", data["hooks"])
        self.assertTrue((HOOKS_DIR / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()
