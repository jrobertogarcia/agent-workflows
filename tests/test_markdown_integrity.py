"""Repository-wide markdown link/anchor, registry, hook, and CI workflow integrity tests."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
ORCHESTRATE_DIR = SKILLS_DIR / "orchestrate"
ORCHESTRATE_SKILL_MD = ORCHESTRATE_DIR / "SKILL.md"
ORCHESTRATE_REFS_DIR = ORCHESTRATE_DIR / "references"
CLAUDE_HOOKS_JSON = ORCHESTRATE_DIR / "hooks" / "claude-settings.json"
WORKFLOW_TEST_YML = ROOT / ".github" / "workflows" / "test.yml"

FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)*?\1")
MD_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
EXTERNAL_SCHEME_RE = re.compile(r"^(?:https?://|mailto:)", re.IGNORECASE)


def _strip_code(text: str) -> str:
    """Remove fenced code blocks and inline code spans while preserving line structure."""
    out_lines: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        if fence_char is None:
            match = FENCE_OPEN_RE.match(line)
            if match:
                fence_char = match.group(1)[0]
                fence_len = len(match.group(1))
                out_lines.append("")
                continue
            out_lines.append(INLINE_CODE_RE.sub("", line))
        else:
            stripped = line.strip()
            if stripped and set(stripped) == {fence_char} and len(stripped) >= fence_len:
                fence_char = None
                fence_len = 0
            out_lines.append("")
    return "\n".join(out_lines)


def _gfm_slug(heading_text: str) -> str:
    """Slugify an ATX heading using GitHub Flavored Markdown anchor rules."""
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", heading_text)
    cleaned = cleaned.replace("`", "")
    cleaned = cleaned.strip().lower()
    out_chars: list[str] = []
    for ch in cleaned:
        if ch.isalnum() or ch in {"-", "_"}:
            out_chars.append(ch)
        elif ch == " ":
            out_chars.append("-")
    return "".join(out_chars)


def _extract_gfm_anchors(text: str) -> set[str]:
    """Return the set of GFM heading anchors in markdown text, ignoring fenced blocks."""
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        if fence_char is None:
            f_match = FENCE_OPEN_RE.match(line)
            if f_match:
                fence_char = f_match.group(1)[0]
                fence_len = len(f_match.group(1))
                continue
            h_match = ATX_HEADING_RE.match(line)
            if h_match:
                base = _gfm_slug(h_match.group(2))
                if not base:
                    continue
                seen = counts.get(base, 0)
                slug = base if seen == 0 else f"{base}-{seen}"
                counts[base] = seen + 1
                anchors.add(slug)
        else:
            stripped = line.strip()
            if stripped and set(stripped) == {fence_char} and len(stripped) >= fence_len:
                fence_char = None
                fence_len = 0
    return anchors


def _discover_markdown_files(root: Path = ROOT) -> list[Path]:
    return sorted(
        p for p in root.rglob("*.md") if ".git" not in p.parts and p.is_file()
    )


def _extract_local_links(text: str) -> list[str]:
    """Extract non-external markdown link targets outside fenced/inline code."""
    stripped = _strip_code(text)
    targets: list[str] = []
    for match in MD_LINK_RE.finditer(stripped):
        raw = match.group(1).strip()
        if raw.startswith("<") and raw.endswith(">"):
            raw = raw[1:-1].strip()
        # Strip optional markdown link title: path "title"
        target = raw.split()[0] if raw else ""
        if not target or EXTERNAL_SCHEME_RE.match(target):
            continue
        targets.append(target)
    return targets


def _resolve_local_target(md_path: Path, target: str, repo_root: Path = ROOT) -> tuple[Path, str | None]:
    """Resolve a relative markdown link target and optional #anchor, rejecting repo escapes."""
    if "#" in target:
        rel_part, anchor = target.split("#", 1)
    else:
        rel_part, anchor = target, None
    resolved = md_path.resolve() if not rel_part else (md_path.parent / rel_part).resolve()
    if not resolved.is_relative_to(repo_root.resolve()):
        raise ValueError(f"Link {target!r} in {md_path} escapes repo root")
    return resolved, anchor


def _extract_section(text: str, heading: str) -> str:
    """Return text under a level-2 markdown section until the next level-2 heading."""
    pattern = re.compile(
        rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s+|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    return match.group(1) if match else ""


def _parse_workflow_jobs(yml_text: str) -> dict[str, str]:
    """Split top-level `jobs:` block into {job_name: job_block_text} using stdlib only."""
    lines = yml_text.splitlines()
    jobs_start = None
    for idx, line in enumerate(lines):
        if line.strip() == "jobs:" and not line.startswith(" "):
            jobs_start = idx + 1
            break
    if jobs_start is None:
        return {}

    jobs: dict[str, list[str]] = {}
    current_job: str | None = None
    for line in lines[jobs_start:]:
        if line and not line.startswith(" "):
            break
        m = re.match(r"^  ([a-zA-Z0-9_-]+):\s*$", line)
        if m:
            current_job = m.group(1)
            jobs[current_job] = []
        elif current_job is not None:
            jobs[current_job].append(line)
    return {name: "\n".join(body) for name, body in jobs.items()}


class MarkdownLinkIntegrityTests(unittest.TestCase):
    def test_all_repo_markdown_links_and_anchors_resolve(self) -> None:
        md_files = _discover_markdown_files()
        self.assertGreater(len(md_files), 15, "Expected >15 markdown files in repo")

        anchor_cache: dict[Path, set[str]] = {}
        links_checked = 0
        for md_path in md_files:
            text = md_path.read_text(encoding="utf-8")
            for target in _extract_local_links(text):
                links_checked += 1
                with self.subTest(file=str(md_path.relative_to(ROOT)), target=target):
                    resolved, anchor = _resolve_local_target(md_path, target)
                    self.assertTrue(
                        resolved.exists(),
                        f"Broken link {target!r} in {md_path.relative_to(ROOT)} -> {resolved}",
                    )
                    if anchor is not None:
                        self.assertTrue(
                            resolved.is_file(),
                            f"Anchor #{anchor} targets non-file {resolved}",
                        )
                        if resolved not in anchor_cache:
                            anchor_cache[resolved] = _extract_gfm_anchors(
                                resolved.read_text(encoding="utf-8")
                            )
                        self.assertIn(
                            anchor.lower(),
                            anchor_cache[resolved],
                            f"Missing anchor #{anchor} in {resolved.relative_to(ROOT)} "
                            f"(from {md_path.relative_to(ROOT)})",
                        )

        self.assertGreaterEqual(links_checked, 30, "Expected at least 30 local markdown links")

    def test_strip_code_and_anchor_edge_cases(self) -> None:
        sample = (
            "Real [link](README.md#skills-index) and `[ignored](missing.md)`.\n"
            "```markdown\n"
            "[fenced](also-missing.md)\n"
            "## Ignored Heading\n"
            "```\n"
            "# Section\n"
            "## Section\n"
            "### Section\n"
        )
        self.assertEqual(_extract_local_links(sample), ["README.md#skills-index"])
        anchors = _extract_gfm_anchors(sample)
        self.assertEqual(anchors, {"section", "section-1", "section-2"})

    def test_path_traversal_outside_repo_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _resolve_local_target(ROOT / "README.md", "../../outside.md")


class RegistryAndSkillReferenceTests(unittest.TestCase):
    def test_agents_md_skill_table_matches_skills_directory_bidirectionally(self) -> None:
        discovered = {p.parent.name for p in SKILLS_DIR.glob("*/SKILL.md")}
        self.assertGreater(len(discovered), 10)

        agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        table_skills = set(re.findall(r"\[SKILL\.md\]\(skills/([a-z0-9-]+)/SKILL\.md\)", agents_text))
        self.assertEqual(
            table_skills,
            discovered,
            "AGENTS.md skills table does not match skills/*/SKILL.md bidirectionally",
        )

    def test_orchestrate_references_and_angle_tokens_resolve(self) -> None:
        ref_files = sorted(ORCHESTRATE_REFS_DIR.glob("*.md"))
        self.assertGreater(len(ref_files), 0)
        ref_stems = {p.stem for p in ref_files}

        skill_text = ORCHESTRATE_SKILL_MD.read_text(encoding="utf-8")
        boot_section = _extract_section(skill_text, "Boot")
        paths_section = _extract_section(skill_text, "Paths")

        boot_refs = set(re.findall(r"^- `<([a-z][a-z0-9-]*)>`:", boot_section, re.MULTILINE))
        paths_line = next(
            (line for line in paths_section.splitlines() if "references/<name>.md" in line),
            "",
        )
        paths_refs = set(re.findall(r"`<([a-z][a-z0-9-]*)>`", paths_line))
        self.assertEqual(
            boot_refs,
            ref_stems,
            "SKILL.md ## Boot reference list does not match references/*.md bidirectionally",
        )
        self.assertEqual(
            paths_refs,
            ref_stems,
            "SKILL.md ## Paths reference list does not match references/*.md bidirectionally",
        )

    def test_dispatch_table_skill_references_resolve(self) -> None:
        dispatch_text = (ORCHESTRATE_REFS_DIR / "dispatch.md").read_text(encoding="utf-8")
        referenced_skills: set[str] = set()
        for line in dispatch_text.splitlines():
            m = re.match(r"^\|\s*`[^`]+`(?:\s*/\s*`[^`]+`)*\s*\|\s*([^|]+)\|", line)
            if not m:
                continue
            skill_col = m.group(1)
            for token in re.findall(r"`([a-z][a-z0-9-]*)`", skill_col):
                referenced_skills.add(token)

        self.assertGreaterEqual(len(referenced_skills), 8)
        self.assertIn("close-out", referenced_skills)
        for skill_name in sorted(referenced_skills):
            with self.subTest(source="dispatch.md", skill=skill_name):
                self.assertTrue(
                    (SKILLS_DIR / skill_name / "SKILL.md").is_file(),
                    f"dispatch.md references missing skill {skill_name!r}",
                )

    def test_cross_skill_relative_doc_references_resolve(self) -> None:
        review_pr_md = SKILLS_DIR / "review-pr" / "SKILL.md"
        review_branch_md = SKILLS_DIR / "review-branch" / "SKILL.md"

        self.assertIn("../review-branch/review-guidelines.md", review_pr_md.read_text(encoding="utf-8"))
        self.assertTrue((review_pr_md.parent / "../review-branch/review-guidelines.md").resolve().is_file())

        self.assertIn("review-guidelines.md", review_branch_md.read_text(encoding="utf-8"))
        self.assertTrue((review_branch_md.parent / "review-guidelines.md").resolve().is_file())


class HookTemplateIntegrityTests(unittest.TestCase):
    def _load_hooks(self) -> dict:
        data = json.loads(CLAUDE_HOOKS_JSON.read_text(encoding="utf-8"))
        self.assertIn("hooks", data)
        return data["hooks"]

    def _run_hook(
        self, command: str, payload: dict, home: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command,
            shell=True,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "HOME": str(home)} if home else None,
        )

    def test_pretooluse_bash_hook_blocks_gh_pr_create_and_allows_safe_commands(self) -> None:
        hooks = self._load_hooks()
        bash_entries = [e for e in hooks["PreToolUse"] if e.get("matcher") == "Bash"]
        self.assertEqual(len(bash_entries), 1)
        cmd = bash_entries[0]["hooks"][0]["command"]

        blocked = self._run_hook(cmd, {"tool_input": {"command": "gh pr create --title x"}})
        self.assertEqual(blocked.returncode, 2)

        for allowed_cmd in ("gh pr view 123", "git status"):
            with self.subTest(command=allowed_cmd):
                res = self._run_hook(cmd, {"tool_input": {"command": allowed_cmd}})
                self.assertEqual(res.returncode, 0)

    def test_pretooluse_edit_write_hook_blocks_json_state_and_allows_other_files(self) -> None:
        hooks = self._load_hooks()
        edit_entries = [e for e in hooks["PreToolUse"] if e.get("matcher") == "Edit|Write"]
        self.assertEqual(len(edit_entries), 1)
        cmd = edit_entries[0]["hooks"][0]["command"]

        for blocked_path in (
            "/tmp/.agent-workflows/repo/stacks/s/stack.json",
            "/tmp/.agent-workflows/repo/feat/state.json",
        ):
            with self.subTest(blocked_path=blocked_path):
                res = self._run_hook(cmd, {"tool_input": {"file_path": blocked_path}})
                self.assertEqual(res.returncode, 2)

        for allowed_path in (
            "/tmp/.agent-workflows/repo/feat/plan.md",
            "/repo/setup.py",
        ):
            with self.subTest(allowed_path=allowed_path):
                res = self._run_hook(cmd, {"tool_input": {"file_path": allowed_path}})
                self.assertEqual(res.returncode, 0)

    def test_postcompact_hook_runs_newest_plugin_or_linked_ctl_status(self) -> None:
        cmd = self._load_hooks()["PostCompact"][0]["hooks"][0]["command"]
        ctl = Path("skills") / "orchestrate" / "scripts" / "ctl.py"
        self.assertTrue((ROOT / ctl).is_file())

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cache = home / ".claude" / "plugins" / "cache" / "agent-workflows" / "agent-workflows"

            def add_copy(root: Path, name: str, mtime: int) -> None:
                path = root / ctl
                path.parent.mkdir(parents=True)
                path.write_text(f"import sys\nprint({name!r}, *sys.argv[1:])\n", encoding="utf-8")
                os.utime(path, (mtime, mtime))

            def run() -> str:
                res = self._run_hook(cmd, {}, home=home)
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout.strip()

            self.assertEqual(run(), "")
            add_copy(home / ".claude", "linked", 1000)
            self.assertEqual(run(), "linked status")
            add_copy(cache / "aaa", "new-plugin", 3000)
            add_copy(cache / "fff", "old-plugin", 2000)
            self.assertEqual(run(), "new-plugin status")


class WorkflowGateIntegrityTests(unittest.TestCase):
    def test_ci_workflow_gates_release_on_all_three_test_jobs(self) -> None:
        yml_text = WORKFLOW_TEST_YML.read_text(encoding="utf-8")

        # Triggers and top-level read-only permissions
        self.assertRegex(yml_text, r"(?ms)^on:\s*\n.*?^\s+push:\s*\n\s+branches:\s*\[main\]")
        self.assertRegex(yml_text, r"(?ms)^on:\s*\n.*?^\s+pull_request:")
        self.assertRegex(yml_text, r"(?ms)^permissions:\s*\n\s+contents:\s*read\b")

        jobs = _parse_workflow_jobs(yml_text)
        for required_job in ("unittest", "markdown-integrity", "replay-tests", "release"):
            self.assertIn(required_job, jobs)

        self.assertIn("python -m unittest discover -s tests -v", jobs["unittest"])
        self.assertIn(
            "python -m unittest tests/test_markdown_integrity.py tests/test_frontmatter.py tests/test_orchestrate_prose.py -v",
            jobs["markdown-integrity"],
        )
        self.assertIn(
            "python -m unittest tests/test_orchestrate_replay.py -v",
            jobs["replay-tests"],
        )

        # No test job may request contents: write
        for job_name in ("unittest", "markdown-integrity", "replay-tests"):
            self.assertNotIn("contents: write", jobs[job_name])

        release_block = jobs["release"]
        needs_match = re.search(r"needs:\s*\[([^\]]+)\]", release_block)
        self.assertIsNotNone(needs_match, "release job must declare needs: [...]")
        needs_set = {item.strip() for item in needs_match.group(1).split(",")}
        self.assertEqual(needs_set, {"unittest", "markdown-integrity", "replay-tests"})

        self.assertIn(
            "if: github.event_name == 'push' && github.ref == 'refs/heads/main'",
            release_block,
        )
        self.assertRegex(release_block, r"(?ms)permissions:\s*\n\s+contents:\s*write\b")


if __name__ == "__main__":
    unittest.main()
