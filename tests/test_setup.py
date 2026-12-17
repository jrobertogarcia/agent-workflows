import contextlib
import io
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None

import setup


class SetupTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo_dir = self.root / "agent-workflows"
        self.skills_dir = self.repo_dir / "skills"
        self.skills_dir.mkdir(parents=True)
        self.agents_dir = self.repo_dir / "agents"
        self.agents_dir.mkdir()
        self.fs = setup.FileSystemManager()

    def add_skill(self, name, description="Test skill"):
        skill_dir = self.skills_dir / name
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text(
            f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nBody text\n",
            encoding="utf-8",
        )
        return skill_dir

    def add_agent(
        self,
        name="orchestrate-step",
        description="Test agent",
        body="# Agent\n\nBody text\n",
        model=None,
        tools=None,
    ):
        agent_dir = self.agents_dir / name
        agent_dir.mkdir(parents=True)
        model_line = f"model: {model}\n" if model is not None else ""
        if isinstance(tools, (list, tuple)):
            tools_line = f"tools: [{', '.join(tools)}]\n"
        elif tools is not None:
            tools_line = f"tools: {tools}\n"
        else:
            tools_line = ""
        (agent_dir / "agent.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n{model_line}{tools_line}---\n\n{body}",
            encoding="utf-8",
        )
        return agent_dir

    def add_skills(self, count=17):
        return [self.add_skill(f"skill-{index:02d}") for index in range(count)]

    def capture_stdout(self, func, *args, **kwargs):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = func(*args, **kwargs)
        return result, output.getvalue()

    def run_quiet(self, func, *args, **kwargs):
        return self.capture_stdout(func, *args, **kwargs)[0]

    def can_create_directory_symlink(self):
        source = self.root / "symlink-probe-source"
        target = self.root / "symlink-probe-target"
        source.mkdir(exist_ok=True)
        try:
            os.symlink(source, target, target_is_directory=True)
            return target.is_symlink()
        except (OSError, NotImplementedError):
            return False
        finally:
            try:
                if target.is_symlink() or target.exists():
                    target.unlink()
            except OSError:
                pass

    def requires_symlink_support(self):
        if not self.can_create_directory_symlink():
            self.skipTest("OS/user permissions do not allow creating directory symlinks")

    def assert_same_path(self, left, right):
        self.assertEqual(os.path.realpath(left), os.path.realpath(right))


class FrontmatterTests(SetupTestCase):
    def test_load_frontmatter_parses_metadata_and_body(self):
        skill = self.add_skill("research-web", "External Research Phase")

        metadata, body = self.fs.load_frontmatter(skill / "SKILL.md")

        self.assertEqual(metadata["name"], "research-web")
        self.assertEqual(metadata["description"], "External Research Phase")
        self.assertNotIn("---", body)
        self.assertIn("# research-web", body)

    def test_load_frontmatter_handles_missing_file(self):
        metadata, body = self.fs.load_frontmatter(self.skills_dir / "missing" / "SKILL.md")

        self.assertEqual(metadata, {})
        self.assertEqual(body, "")

    def test_load_frontmatter_falls_back_when_closing_delimiter_missing(self):
        path = self.root / "unclosed.md"
        raw = "---\nname: unclosed\n# Body without closing delimiter\n"
        path.write_text(raw, encoding="utf-8")

        metadata, body = self.fs.load_frontmatter(path)

        self.assertEqual(metadata, {})
        self.assertEqual(body, raw)

    def test_load_frontmatter_parses_nested_maps_lists_scalars_and_comments(self):
        path = self.root / "rich.md"
        path.write_text(
            "---\n"
            "# leading comment\n"
            "name: rich-skill\n"
            'description: "Contains: colons, \\"quotes\\", and # hash"\n'
            "single_quoted: 'it''s literal \\\\ and # hash'\n"
            "unquoted_colon: http://example.com:8080/path # trailing comment\n"
            "\n"
            "metadata:\n"
            "  author: team-a\n"
            "  version: 2\n"
            "  ratio: 1.5\n"
            "  enabled: true\n"
            "  disabled: false\n"
            "  empty_val: null\n"
            "  nested:\n"
            "    key: value\n"
            "tags:\n"
            "  - alpha\n"
            "  - beta\n"
            "flow_list: [one, \"two, three\", 4, true]\n"
            "flow_map: {a: 1, b: \"x: y\"}\n"
            "literal_clip: |\n"
            "  line one\n"
            "  line two\n"
            "literal_strip: |-\n"
            "  stripped one\n"
            "  stripped two\n"
            "folded_clip: >\n"
            "  hello\n"
            "  world\n"
            "\n"
            "  next para\n"
            "folded_strip: >-\n"
            "  compact\n"
            "  line\n"
            "---\n\n"
            "# Body\n",
            encoding="utf-8",
        )

        metadata, body = self.fs.load_frontmatter(path)

        self.assertEqual(metadata["name"], "rich-skill")
        self.assertEqual(metadata["description"], 'Contains: colons, "quotes", and # hash')
        self.assertEqual(metadata["single_quoted"], "it's literal \\\\ and # hash")
        self.assertEqual(metadata["unquoted_colon"], "http://example.com:8080/path")
        self.assertEqual(
            metadata["metadata"],
            {
                "author": "team-a",
                "version": 2,
                "ratio": 1.5,
                "enabled": True,
                "disabled": False,
                "empty_val": None,
                "nested": {"key": "value"},
            },
        )
        self.assertEqual(metadata["tags"], ["alpha", "beta"])
        self.assertEqual(metadata["flow_list"], ["one", "two, three", 4, True])
        self.assertEqual(metadata["flow_map"], {"a": 1, "b": "x: y"})
        self.assertEqual(metadata["literal_clip"], "line one\nline two\n")
        self.assertEqual(metadata["literal_strip"], "stripped one\nstripped two")
        self.assertEqual(metadata["folded_clip"], "hello world\nnext para\n")
        self.assertEqual(metadata["folded_strip"], "compact line")
        self.assertEqual(body.strip(), "# Body")


class ManagedTargetTests(SetupTestCase):
    def test_symlink_into_repo_is_managed(self):
        self.requires_symlink_support()
        source = self.add_skill("managed-skill")
        target = self.root / "target"
        os.symlink(source, target, target_is_directory=True)

        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_broken_symlink_inside_repo_is_managed(self):
        self.requires_symlink_support()
        target = self.root / "broken-link"
        os.symlink(self.repo_dir / "missing", target)

        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_relative_broken_symlink_inside_repo_is_managed(self):
        self.requires_symlink_support()
        target = self.root / "relative-broken-link"
        os.symlink(Path("agent-workflows") / "missing", target)

        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_broken_symlink_with_agent_workflows_name_outside_repo_is_unmanaged(self):
        self.requires_symlink_support()
        target = self.root / "lookalike-broken-link"
        os.symlink(self.root / "my-agent-workflows-notes" / "missing", target)

        self.assertFalse(self.fs.is_managed_target(target, self.repo_dir))

    def test_symlink_into_other_checkout_is_managed(self):
        self.requires_symlink_support()
        other_repo = self.root / "other-checkout"
        (other_repo / "setup.py").parent.mkdir(parents=True)
        (other_repo / "setup.py").write_text("# setup\n", encoding="utf-8")
        other_skill = other_repo / "skills" / "remote-skill"
        other_skill.mkdir(parents=True)
        (other_skill / "SKILL.md").write_text("---\nname: remote-skill\n---\n", encoding="utf-8")
        other_agent = other_repo / "agents" / "orchestrate-step"
        other_agent.mkdir(parents=True)
        (other_agent / "agent.md").write_text("---\nname: orchestrate-step\n---\n", encoding="utf-8")

        cases = [
            ("skill_dir", other_skill, True),
            ("skill_file", other_skill / "SKILL.md", False),
            ("agent_dir", other_agent, True),
            ("agent_file", other_agent / "agent.md", False),
        ]
        for label, source, is_dir in cases:
            with self.subTest(kind=label):
                target = self.root / f"link-{label}"
                os.symlink(source, target, target_is_directory=is_dir)
                self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_valid_and_broken_symlink_into_install_dir_is_managed(self):
        self.requires_symlink_support()
        install_dir = self.root / "home" / ".local" / "share" / "agent-workflows"
        installed_skill = install_dir / "skills" / "demo"
        installed_skill.mkdir(parents=True)
        (installed_skill / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")

        valid_link = self.root / "valid-install-link"
        os.symlink(installed_skill, valid_link, target_is_directory=True)
        broken_link = self.root / "broken-install-link"
        os.symlink(install_dir / "agents" / "gone.md", broken_link)

        self.assertTrue(self.fs.is_managed_target(valid_link, self.repo_dir, install_dir=install_dir))
        self.assertTrue(self.fs.is_managed_target(broken_link, self.repo_dir, install_dir=install_dir))

    def test_directory_marker_is_managed(self):
        target = self.root / "copied-skill"
        target.mkdir()
        (target / setup.FileSystemManager.MARKER_FILE).touch()

        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_source_signature_file_is_managed(self):
        target = self.root / "skill.agent.md"
        target.write_text(setup.FileSystemManager.SIGNATURE_COMMENT + "body", encoding="utf-8")

        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_compiler_source_tag_file_is_managed(self):
        target = self.root / "skill.mdc"
        target.write_text("---\nsource: agent-workflows\n---\n", encoding="utf-8")

        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_source_marker_past_line_five_in_frontmatter_is_managed(self):
        target = self.root / "long-frontmatter.mdc"
        target.write_text(
            "---\n"
            "name: demo\n"
            "description: |\n"
            "  line 1\n"
            "  line 2\n"
            "  line 3\n"
            "  line 4\n"
            "alwaysApply: false\n"
            "source: agent-workflows\n"
            "---\n\n"
            "# Body\n",
            encoding="utf-8",
        )

        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))

    def test_body_prose_mentioning_source_marker_is_unmanaged(self):
        with_frontmatter = self.root / "notes-with-fm.md"
        with_frontmatter.write_text(
            "---\n"
            "title: User notes\n"
            "---\n\n"
            "The installer tags files with:\n"
            "source: agent-workflows\n"
            "<!-- Source: agent-workflows -->\n",
            encoding="utf-8",
        )
        plain_doc = self.root / "notes-plain.md"
        plain_doc.write_text(
            "# User notes\n\n"
            "Mentioning source: agent-workflows in prose.\n"
            "<!-- Source: agent-workflows -->\n",
            encoding="utf-8",
        )

        self.assertFalse(self.fs.is_managed_target(with_frontmatter, self.repo_dir))
        self.assertFalse(self.fs.is_managed_target(plain_doc, self.repo_dir))

    def test_ordinary_user_targets_are_unmanaged(self):
        user_file = self.root / "user.md"
        user_file.write_text("user-owned", encoding="utf-8")
        user_dir = self.root / "user-dir"
        user_dir.mkdir()

        self.assertFalse(self.fs.is_managed_target(user_file, self.repo_dir))
        self.assertFalse(self.fs.is_managed_target(user_dir, self.repo_dir))

    def test_markdown_heading_does_not_skip_to_later_source_marker(self):
        heading_then_html = self.root / "heading-html.md"
        heading_then_html.write_text("# User Notes\n\n<!-- Source: agent-workflows -->\n", encoding="utf-8")
        heading_then_hash = self.root / "heading-hash.md"
        heading_then_hash.write_text("# User Notes\n# source: agent-workflows\n", encoding="utf-8")

        self.assertFalse(self.fs.is_managed_target(heading_then_html, self.repo_dir))
        self.assertFalse(self.fs.is_managed_target(heading_then_hash, self.repo_dir))

        codex_toml = self.root / "agent.toml"
        codex_toml.write_text('# source: agent-workflows\nname = "x"\n', encoding="utf-8")
        leading_html_comments = self.root / "legacy-rule.md"
        leading_html_comments.write_text(
            "<!-- header -->\n<!-- Source: agent-workflows -->\n# Heading\n",
            encoding="utf-8",
        )

        self.assertTrue(self.fs.is_managed_target(codex_toml, self.repo_dir))
        self.assertTrue(self.fs.is_managed_target(leading_html_comments, self.repo_dir))


class LinkOrCopyTests(SetupTestCase):
    def test_new_target_is_linked_successfully(self):
        self.requires_symlink_support()
        source = self.add_skill("new-target")
        target = self.root / "target"

        installed = self.run_quiet(self.fs.link_or_copy, source, target, self.repo_dir, is_directory=True)

        self.assertTrue(installed)
        self.assertTrue(target.is_symlink())
        self.assert_same_path(target.resolve(), source)

    def test_existing_managed_target_is_replaced(self):
        self.requires_symlink_support()
        old_source = self.add_skill("old-source")
        new_source = self.add_skill("new-source")
        target = self.root / "target"
        os.symlink(old_source, target, target_is_directory=True)

        installed = self.run_quiet(self.fs.link_or_copy, new_source, target, self.repo_dir, is_directory=True)

        self.assertTrue(installed)
        self.assertTrue(target.is_symlink())
        self.assert_same_path(target.resolve(), new_source)

    def test_existing_unmanaged_target_is_skipped_by_default(self):
        source = self.add_skill("source")
        target = self.root / "target"
        target.mkdir()
        (target / "README.md").write_text("user-owned", encoding="utf-8")

        installed, output = self.capture_stdout(
            self.fs.link_or_copy,
            source,
            target,
            self.repo_dir,
            is_directory=True,
        )

        self.assertFalse(installed)
        self.assertIn("Skipped unmanaged existing target", output)
        self.assertTrue((target / "README.md").exists())
        self.assertFalse(target.is_symlink())

    def test_force_replaces_unmanaged_target(self):
        self.requires_symlink_support()
        source = self.add_skill("source")
        target = self.root / "target"
        target.mkdir()
        (target / "README.md").write_text("user-owned", encoding="utf-8")

        installed = self.run_quiet(self.fs.link_or_copy, source, target, self.repo_dir, is_directory=True, force=True)

        self.assertTrue(installed)
        self.assertTrue(target.is_symlink())
        self.assert_same_path(target.resolve(), source)

    def test_symlink_failure_falls_back_to_directory_copy_with_marker(self):
        source = self.add_skill("copy-source")
        target = self.root / "copied-target"

        with mock.patch("setup.os.symlink", side_effect=OSError("no symlink")):
            installed = self.run_quiet(self.fs.link_or_copy, source, target, self.repo_dir, is_directory=True)

        self.assertTrue(installed)
        self.assertTrue(target.is_dir())
        self.assertTrue((target / setup.FileSystemManager.MARKER_FILE).exists())
        self.assertTrue((target / "SKILL.md").exists())

    def test_symlink_failure_falls_back_to_file_copy_with_signature(self):
        source_dir = self.add_skill("file-source")
        source = source_dir / "SKILL.md"
        target = self.root / "file-source.agent.md"
        plain_source = self.root / "plain.md"
        plain_source.write_text("# Plain\n", encoding="utf-8")
        plain_target = self.root / "plain-copy.md"

        with mock.patch("setup.os.symlink", side_effect=OSError("no symlink")):
            installed = self.run_quiet(self.fs.link_or_copy, source, target, self.repo_dir)
            plain_installed = self.run_quiet(self.fs.link_or_copy, plain_source, plain_target, self.repo_dir)

        self.assertTrue(installed)
        lines = target.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "---")
        self.assertIn("source: agent-workflows", lines[1])
        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))
        self.assertTrue(plain_installed)
        self.assertTrue(plain_target.read_text(encoding="utf-8").startswith(setup.FileSystemManager.SIGNATURE_COMMENT))


class GlobalInstallTests(SetupTestCase):
    def make_config(self):
        return setup.AppConfig(home_dir=self.root / "home")

    def test_agents_dir_without_codex_dir_does_not_install_codex_skills(self):
        self.add_skills()
        config = self.make_config()
        (config.home / ".agents").mkdir(parents=True)

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        self.assertFalse((config.home / ".agents" / "skills").exists())

    def test_install_global_only_configures_detected_parent_directories(self):
        self.add_skills()
        config = self.make_config()
        (config.home / ".codex").mkdir(parents=True)

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        self.assertTrue((config.home / ".agents" / "skills").exists())
        self.assertFalse((config.home / ".claude" / "skills").exists())
        self.assertFalse((config.home / ".copilot" / "skills").exists())

    def test_install_and_uninstall_global_codex_targets(self):
        self.requires_symlink_support()
        self.add_skills()
        config = self.make_config()
        (config.home / ".codex").mkdir(parents=True)

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)
        installed = list((config.home / ".agents" / "skills").iterdir())
        installed_are_symlinks = [item.is_symlink() for item in installed]
        self.run_quiet(setup.uninstall_global, self.skills_dir, config, self.fs)
        remaining = list((config.home / ".agents" / "skills").iterdir())

        self.assertEqual(len(installed), 17)
        self.assertTrue(all(installed_are_symlinks))
        self.assertEqual(remaining, [])

    def test_global_install_skips_unmanaged_collision_and_installs_others(self):
        self.add_skills()
        config = self.make_config()
        codex_skills = config.home / ".agents" / "skills"
        (config.home / ".codex").mkdir(parents=True)
        codex_skills.mkdir(parents=True)
        collision = codex_skills / "skill-00"
        collision.mkdir()
        (collision / "README.md").write_text("user-owned", encoding="utf-8")

        _, output = self.capture_stdout(setup.install_global, self.skills_dir, config, self.fs)

        installed = [
            item
            for item in codex_skills.iterdir()
            if item.name != "skill-00" and self.fs.is_managed_target(item, self.repo_dir)
        ]
        self.assertIn("Skipped unmanaged existing target", output)
        self.assertTrue((collision / "README.md").exists())
        self.assertEqual(len(installed), 16)

    def test_global_install_symlink_failure_falls_back_to_copied_skills(self):
        self.add_skills()
        config = self.make_config()
        codex_skills = config.home / ".agents" / "skills"
        (config.home / ".codex").mkdir(parents=True)
        codex_skills.mkdir(parents=True)

        with mock.patch("setup.os.symlink", side_effect=OSError("no symlink")):
            self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        installed = list(codex_skills.iterdir())
        self.assertEqual(len(installed), 17)
        self.assertTrue(all(item.is_dir() for item in installed))
        self.assertTrue(all((item / setup.FileSystemManager.MARKER_FILE).exists() for item in installed))

    def test_global_install_force_replaces_unmanaged_collision(self):
        self.requires_symlink_support()
        self.add_skills()
        config = self.make_config()
        codex_skills = config.home / ".agents" / "skills"
        (config.home / ".codex").mkdir(parents=True)
        codex_skills.mkdir(parents=True)
        collision = codex_skills / "skill-00"
        collision.mkdir()
        (collision / "README.md").write_text("user-owned", encoding="utf-8")

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs, force=True)

        installed = list(codex_skills.iterdir())
        self.assertEqual(len(installed), 17)
        self.assertTrue((codex_skills / "skill-00").is_symlink())

    def make_copilot_home(self):
        config = self.make_config()
        (config.home / ".copilot").mkdir(parents=True)
        return config

    def add_legacy_copilot_agent_files(self, config):
        """Creates a managed signature file, a managed symlink (when supported) and a user-owned agent file."""
        agents = config.home / ".copilot" / "agents"
        agents.mkdir(parents=True)
        managed = [agents / "skill-00.agent.md"]
        managed[0].write_text(setup.FileSystemManager.SIGNATURE_COMMENT + "legacy", encoding="utf-8")
        if self.can_create_directory_symlink():
            managed.append(agents / "skill-01.agent.md")
            os.symlink(self.skills_dir / "skill-01" / "SKILL.md", managed[1])
        unmanaged = agents / "mine.agent.md"
        unmanaged.write_text("user-owned", encoding="utf-8")
        return managed, unmanaged

    def test_install_global_copilot_installs_skill_directories(self):
        self.add_skills()
        config = self.make_copilot_home()

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        installed = list((config.home / ".copilot" / "skills").iterdir())
        self.assertEqual(len(installed), 17)
        self.assertTrue(all(self.fs.is_managed_target(item, self.repo_dir) for item in installed))
        self.assertFalse((config.home / ".copilot" / "agents").exists())

    def test_link_removes_legacy_managed_copilot_agent_files_and_preserves_unmanaged(self):
        self.add_skills()
        config = self.make_copilot_home()
        managed, unmanaged = self.add_legacy_copilot_agent_files(config)

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        self.assertFalse(any(item.exists() or item.is_symlink() for item in managed))
        self.assertEqual(unmanaged.read_text(encoding="utf-8"), "user-owned")

    def test_unlink_removes_legacy_managed_copilot_agent_files_and_preserves_unmanaged(self):
        self.add_skills()
        config = self.make_copilot_home()
        managed, unmanaged = self.add_legacy_copilot_agent_files(config)

        self.run_quiet(setup.uninstall_global, self.skills_dir, config, self.fs)

        self.assertFalse(any(item.exists() or item.is_symlink() for item in managed))
        self.assertEqual(unmanaged.read_text(encoding="utf-8"), "user-owned")

    def test_link_and_unlink_preserve_unmanaged_copilot_skill_directory(self):
        self.add_skills()
        config = self.make_copilot_home()
        user_skill = config.home / ".copilot" / "skills" / "gh-stack"
        user_skill.mkdir(parents=True)
        (user_skill / "SKILL.md").write_text("user-owned", encoding="utf-8")

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)
        self.assertEqual((user_skill / "SKILL.md").read_text(encoding="utf-8"), "user-owned")
        self.run_quiet(setup.uninstall_global, self.skills_dir, config, self.fs)

        self.assertEqual((user_skill / "SKILL.md").read_text(encoding="utf-8"), "user-owned")
        self.assertEqual(list((config.home / ".copilot" / "skills").iterdir()), [user_skill])

    def test_uninstall_global_preserves_unmanaged_files(self):
        self.add_skills()
        config = self.make_config()
        codex_skills = config.home / ".agents" / "skills"
        codex_skills.mkdir(parents=True)
        unmanaged = codex_skills / "user-skill"
        unmanaged.mkdir()
        (unmanaged / "README.md").write_text("user-owned", encoding="utf-8")

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)
        self.run_quiet(setup.uninstall_global, self.skills_dir, config, self.fs)

        self.assertTrue((unmanaged / "README.md").exists())
        self.assertEqual(list(codex_skills.iterdir()), [unmanaged])

    def test_install_and_uninstall_global_cursor_and_windsurf_skills(self):
        self.requires_symlink_support()
        self.add_skills(count=3)
        config = self.make_config()
        (config.home / ".cursor").mkdir(parents=True)
        (config.home / ".windsurf").mkdir(parents=True)

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        for host_dir in (".cursor", ".windsurf"):
            skills_path = config.home / host_dir / "skills"
            installed = list(skills_path.iterdir())
            self.assertEqual(len(installed), 3)
            self.assertTrue(all(item.is_symlink() for item in installed))

        self.run_quiet(setup.uninstall_global, self.skills_dir, config, self.fs)

        for host_dir in (".cursor", ".windsurf"):
            self.assertEqual(list((config.home / host_dir / "skills").iterdir()), [])

    def test_install_global_skips_cursor_and_windsurf_when_absent(self):
        self.add_skills(count=2)
        config = self.make_config()
        (config.home / ".claude").mkdir(parents=True)

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        self.assertFalse((config.home / ".cursor").exists())
        self.assertFalse((config.home / ".windsurf").exists())

    def test_install_global_exposes_write_prose_scripts(self):
        repo_skills = Path(setup.__file__).resolve().parent / "skills"
        config = self.make_config()
        (config.home / ".claude").mkdir(parents=True)

        self.run_quiet(setup.install_global, repo_skills, config, self.fs)

        installed_skill = config.home / ".claude" / "skills" / "write-prose"
        self.assertTrue((installed_skill / "SKILL.md").is_file())
        for script_name in ("lint_prose.py", "voice_bank.py"):
            with self.subTest(script=script_name):
                self.assertTrue((installed_skill / "scripts" / script_name).is_file())


class AgentInstallTests(SetupTestCase):
    HOST_PARENTS = {
        "claude": (".claude",),
        "gemini": (".gemini", "config"),
        "copilot": (".copilot",),
        "codex": (".codex",),
    }

    def make_home(self, hosts=None, home_name="home"):
        config = setup.AppConfig(home_dir=self.root / home_name)
        for host in hosts or self.HOST_PARENTS:
            parent = config.home.joinpath(*self.HOST_PARENTS[host])
            parent.mkdir(parents=True)
        return config

    def agent_dir(self, config, host):
        return next(target.path for target in config.agent_targets if target.name == host)

    def agent_path(self, config, host, name="orchestrate-step"):
        agent_target = next(target for target in config.agent_targets if target.name == host)
        return agent_target.path / f"{name}{agent_target.file_suffix}"

    def link(self, config, **kwargs):
        return self.capture_stdout(setup.install_global, self.skills_dir, config, self.fs, **kwargs)[1]

    def unlink(self, config):
        self.run_quiet(setup.uninstall_global, self.skills_dir, config, self.fs)

    def test_link_installs_agent_only_for_detected_hosts(self):
        self.requires_symlink_support()
        self.add_skills()
        self.add_agent()
        for host in self.HOST_PARENTS:
            with self.subTest(host=host):
                config = self.make_home([host], home_name=f"home-{host}")

                self.link(config)

                installed = self.agent_path(config, host)
                self.assertTrue(installed.exists())
                self.assertTrue(self.fs.is_managed_target(installed, self.repo_dir))
                if host == "gemini":
                    self.assertTrue((installed / "agent.md").is_file())
                for other in self.HOST_PARENTS:
                    if other != host:
                        self.assertFalse(self.agent_dir(config, other).exists())

    def test_relink_keeps_agent_in_every_dir(self):
        self.requires_symlink_support()
        self.add_skills()
        self.add_agent()
        config = self.make_home()
        legacy_dir = self.agent_dir(config, "copilot")
        legacy_dir.mkdir()
        legacy = legacy_dir / "skill-00.agent.md"
        legacy.write_text(setup.FileSystemManager.SIGNATURE_COMMENT + "legacy", encoding="utf-8")

        self.link(config)
        self.link(config)

        for host in self.HOST_PARENTS:
            with self.subTest(host=host):
                installed = self.agent_path(config, host)
                self.assertTrue(installed.exists())
                self.assertTrue(self.fs.is_managed_target(installed, self.repo_dir))
        self.assertTrue((legacy_dir / "orchestrate-step.agent.md").exists())
        self.assertFalse(legacy.exists())

    def test_unlink_removes_agent_from_every_dir(self):
        self.requires_symlink_support()
        self.add_skills()
        self.add_agent()
        config = self.make_home()

        self.link(config)
        self.unlink(config)

        for host in self.HOST_PARENTS:
            with self.subTest(host=host):
                remaining = [
                    item
                    for item in self.agent_dir(config, host).iterdir()
                    if self.fs.is_managed_target(item, self.repo_dir)
                ]
                self.assertEqual(remaining, [])

    def test_link_and_unlink_preserve_unmanaged_agent_files(self):
        self.requires_symlink_support()
        self.add_skills()
        self.add_agent()
        config = self.make_home()
        user_files = [
            self.agent_dir(config, "claude") / "mine.md",
            self.agent_dir(config, "copilot") / "mine.agent.md",
            self.agent_dir(config, "codex") / "mine.toml",
            self.agent_dir(config, "gemini") / "mine" / "agent.md",
        ]
        for user_file in user_files:
            user_file.parent.mkdir(parents=True)
            user_file.write_text("user-owned", encoding="utf-8")

        self.link(config)
        for user_file in user_files:
            self.assertEqual(user_file.read_text(encoding="utf-8"), "user-owned")
        self.unlink(config)

        for user_file in user_files:
            self.assertEqual(user_file.read_text(encoding="utf-8"), "user-owned")

    @unittest.skipIf(tomllib is None, "tomllib requires Python 3.11+")
    def test_codex_agent_toml_parses_with_three_keys_and_marker(self):
        self.add_skills()
        self.add_agent(description="Run one step", body="# Agent\n\nBody text\n")
        config = self.make_home(["codex"])

        self.link(config)

        installed = self.agent_path(config, "codex")
        parsed = tomllib.loads(installed.read_text(encoding="utf-8"))
        self.assertEqual(set(parsed), {"name", "description", "developer_instructions"})
        self.assertEqual(parsed["name"], "orchestrate-step")
        self.assertEqual(parsed["description"], "Run one step")
        self.assertEqual(parsed["developer_instructions"], "# Agent\n\nBody text")
        self.assertIn("# source: agent-workflows", installed.read_text(encoding="utf-8").splitlines()[:5])
        self.assertTrue(self.fs.is_managed_target(installed, self.repo_dir))

    @unittest.skipIf(tomllib is None, "tomllib requires Python 3.11+")
    def test_codex_agent_toml_round_trips_hostile_text(self):
        description = 'He said "hi" and used \\'
        bodies = [
            '"""\n\'\'\'\n\\\nliteral \\n here\nC:\\path\\\ttab\x01\x7f caf\u00e9 \u2603\nends with a quote"',
            "ends with a backslash \\",
        ]
        for body in bodies:
            with self.subTest(body=body):
                text = setup.build_codex_agent_toml("agent", {"description": description}, body)

                parsed = tomllib.loads(text)

                self.assertEqual(parsed["name"], "agent")
                self.assertEqual(parsed["description"], description)
                self.assertEqual(parsed["developer_instructions"], body.strip())

    def test_unmanaged_agent_collision_skipped_without_force(self):
        self.add_skills()
        self.add_agent()
        config = self.make_home(["claude", "codex", "copilot"])
        collisions = [self.agent_path(config, host) for host in ("claude", "codex", "copilot")]
        for collision in collisions:
            collision.parent.mkdir(parents=True)
            collision.write_text("user-owned", encoding="utf-8")

        output = self.link(config)

        self.assertIn("Skipped unmanaged existing target", output)
        for collision in collisions:
            self.assertEqual(collision.read_text(encoding="utf-8"), "user-owned")

    def test_force_replaces_unmanaged_agent_collision(self):
        self.requires_symlink_support()
        self.add_skills()
        agent_dir = self.add_agent(model="opus")
        config = self.make_home(["claude", "codex", "copilot"])
        collisions = [self.agent_path(config, host) for host in ("claude", "codex", "copilot")]
        for collision in collisions:
            collision.parent.mkdir(parents=True)
            collision.write_text("user-owned", encoding="utf-8")

        self.link(config, force=True)

        claude_agent, codex_agent, copilot_agent = collisions
        self.assertTrue(self.fs.is_managed_target(copilot_agent, self.repo_dir))
        self.assertNotIn("model:", copilot_agent.read_text(encoding="utf-8"))
        self.assertTrue(claude_agent.is_symlink())
        self.assert_same_path(claude_agent.resolve(), agent_dir / "agent.md")
        self.assertTrue(self.fs.is_managed_target(codex_agent, self.repo_dir))
        if tomllib is not None:
            self.assertEqual(tomllib.loads(codex_agent.read_text(encoding="utf-8"))["name"], "orchestrate-step")

    def test_symlink_failure_copies_agents_with_markers(self):
        self.add_skills()
        self.add_agent(description="Run one step")
        config = self.make_home(["claude", "gemini", "copilot"])

        with mock.patch("setup.os.symlink", side_effect=OSError("no symlink")):
            self.link(config)
            self.link(config)

        for host in ("claude", "copilot"):
            with self.subTest(host=host):
                installed = self.agent_path(config, host)
                content = installed.read_text(encoding="utf-8")
                self.assertTrue(content.startswith("---\n"))
                meta, _ = self.fs.load_frontmatter(installed)
                self.assertEqual(meta.get("description"), "Run one step")
                self.assertTrue(self.fs.is_managed_target(installed, self.repo_dir))
        gemini_agent = self.agent_path(config, "gemini")
        self.assertTrue(gemini_agent.is_dir())
        self.assertTrue((gemini_agent / setup.FileSystemManager.MARKER_FILE).exists())

        self.unlink(config)

        for host in ("claude", "gemini", "copilot"):
            self.assertEqual(list(self.agent_dir(config, host).iterdir()), [])

    def test_non_claude_hosts_install_orchestrate_step_without_model(self):
        self.add_skills()
        self.add_agent(description="Run one step", model="opus")
        config = self.make_home()

        self.link(config)

        claude_meta, _ = self.fs.load_frontmatter(self.agent_path(config, "claude"))
        self.assertEqual(claude_meta.get("model"), "opus")
        gemini_meta, _ = self.fs.load_frontmatter(self.agent_path(config, "gemini") / "agent.md")
        self.assertNotIn("model", gemini_meta)

        copilot_agent = self.agent_path(config, "copilot")
        self.assertTrue(copilot_agent.is_file())
        self.assertFalse(copilot_agent.is_symlink())
        self.assertTrue(self.fs.is_managed_target(copilot_agent, self.repo_dir))
        content = copilot_agent.read_text(encoding="utf-8")
        self.assertTrue(content.startswith("---\n"))
        self.assertNotIn("model:", content)
        copilot_meta, copilot_body = self.fs.load_frontmatter(copilot_agent)
        self.assertEqual(copilot_meta.get("description"), "Run one step")
        self.assertEqual(copilot_body.strip(), "# Agent\n\nBody text")

        codex_text = self.agent_path(config, "codex").read_text(encoding="utf-8")
        if tomllib is not None:
            self.assertNotIn("model", tomllib.loads(codex_text))
        else:
            self.assertNotIn("model", codex_text)

    def test_build_copilot_agent_md_strips_only_frontmatter_model_and_tools(self):
        with self.subTest(case="no model or tools"):
            self.assertEqual(
                setup.build_copilot_agent_md("---\nname: a\n---\n\nBody\n"),
                "---\n# source: agent-workflows\nname: a\n---\n\nBody\n",
            )
        with self.subTest(case="model in body"):
            self.assertEqual(
                setup.build_copilot_agent_md("---\nname: a\nmodel: opus\n---\n\nmodel: keep\n"),
                "---\n# source: agent-workflows\nname: a\n---\n\nmodel: keep\n",
            )
        with self.subTest(case="inline tools and tools in body"):
            self.assertEqual(
                setup.build_copilot_agent_md("---\nname: a\ntools: [Read, Grep, Glob]\n---\n\ntools: keep\n"),
                "---\n# source: agent-workflows\nname: a\n---\n\ntools: keep\n",
            )
        with self.subTest(case="multiline block tools"):
            self.assertEqual(
                setup.build_copilot_agent_md(
                    "---\nname: a\ntools:\n  - Read\n  - Grep\ndescription: keep\n---\n\nBody\n"
                ),
                "---\n# source: agent-workflows\nname: a\ndescription: keep\n---\n\nBody\n",
            )
        with self.subTest(case="unindented block tools"):
            self.assertEqual(
                setup.build_copilot_agent_md(
                    "---\nname: a\ntools:\n- Read\n- Grep\ndescription: keep\n---\n\nBody\n"
                ),
                "---\n# source: agent-workflows\nname: a\ndescription: keep\n---\n\nBody\n",
            )
        with self.subTest(case="model and tools combined"):
            self.assertEqual(
                setup.build_copilot_agent_md("---\nname: a\nmodel: opus\ntools: [Read, Grep]\n---\n\nBody\n"),
                "---\n# source: agent-workflows\nname: a\n---\n\nBody\n",
            )
        with self.subTest(case="crlf"):
            self.assertEqual(
                setup.build_copilot_agent_md(
                    "---\r\nname: a\r\nmodel: opus\r\ntools: [Read, Grep]\r\n---\r\n\r\nBody\r\n"
                ),
                "---\r\n# source: agent-workflows\r\nname: a\r\n---\r\n\r\nBody\r\n",
            )
        with self.subTest(case="no frontmatter"):
            self.assertEqual(
                setup.build_copilot_agent_md("Body\nmodel: keep\ntools: keep\n"),
                setup.FileSystemManager.SIGNATURE_COMMENT + "Body\nmodel: keep\ntools: keep\n",
            )

    def test_copilot_agent_replaces_previous_managed_symlink(self):
        self.requires_symlink_support()
        self.add_skills()
        agent_dir = self.add_agent(model="opus")
        config = self.make_home(["copilot"])
        target = self.agent_path(config, "copilot")
        target.parent.mkdir(parents=True)
        os.symlink(agent_dir / "agent.md", target)

        self.link(config)

        self.assertFalse(target.is_symlink())
        self.assertTrue(self.fs.is_managed_target(target, self.repo_dir))
        self.assertNotIn("model:", target.read_text(encoding="utf-8"))

        self.unlink(config)

        self.assertFalse(target.exists())

    def test_relink_removes_deleted_light_agent_from_every_host(self):
        self.add_skills()
        self.add_agent()
        light = self.add_agent(name="orchestrate-step-light", model="sonnet")
        config = self.make_home()

        self.link(config)
        self.fs.clean_target(light)
        self.link(config)

        for host in self.HOST_PARENTS:
            with self.subTest(host=host):
                names = sorted(item.name for item in self.agent_dir(config, host).iterdir())
                self.assertEqual(names, [self.agent_path(config, host).name])

    def test_gemini_agent_md_sets_permissions_and_preserves_body(self):
        self.add_skills()
        self.add_agent(description="Run one step", body="# Agent\n\nBody text\n")
        config = self.make_home(["gemini"])

        self.link(config)

        installed = self.agent_path(config, "gemini")
        self.assertTrue(installed.is_dir())
        self.assertFalse(installed.is_symlink())
        self.assertTrue((installed / setup.FileSystemManager.MARKER_FILE).exists())
        self.assertTrue(self.fs.is_managed_target(installed, self.repo_dir))

        content = (installed / "agent.md").read_text(encoding="utf-8")
        expected = (
            "---\n"
            "name: orchestrate-step\n"
            'description: "Run one step"\n'
            "subagent: true\n"
            "mainAgent: false\n"
            "tools: [read_file, edit_file, write_file, run_command, manage_task, search_web]\n"
            "---\n\n"
            "# Agent\n\nBody text\n"
        )
        self.assertEqual(content, expected)
        metadata, body = self.fs.load_frontmatter(installed / "agent.md")
        self.assertNotIn("model", metadata)
        self.assertEqual(body.strip(), "# Agent\n\nBody text")

    def test_gemini_agent_md_readonly_vs_write_tools(self):
        full_tools_line = f"\ntools: [{', '.join(setup.GEMINI_AGENT_TOOLS)}]\n"
        readonly_tools_line = f"\ntools: [{', '.join(setup.GEMINI_READONLY_AGENT_TOOLS)}]\n"

        for label, tools in (
            ("readonly list", ["Read", "Grep", "Glob"]),
            ("readonly string", "Read, Grep"),
            ("empty list", []),
        ):
            with self.subTest(case=label):
                rendered = setup.build_gemini_agent_md("prose-critic", {"description": "Critic", "tools": tools}, "Body")
                self.assertIn(readonly_tools_line, rendered)

        for label, meta in (
            ("omitted tools", {"description": "Worker"}),
            ("none tools", {"description": "Worker", "tools": None}),
        ):
            with self.subTest(case=label):
                rendered = setup.build_gemini_agent_md("worker", meta, "Body")
                self.assertIn(full_tools_line, rendered)

        write_tools = (
            "Write",
            "Edit",
            "MultiEdit",
            "Bash",
            "NotebookEdit",
            "write_file",
            "edit_file",
            "run_command",
        )
        for write_tool in write_tools:
            with self.subTest(write_tool=write_tool):
                rendered = setup.build_gemini_agent_md(
                    "worker",
                    {"description": "Worker", "tools": ["Read", write_tool]},
                    "Body",
                )
                self.assertIn(full_tools_line, rendered)

        with self.subTest(case="case-insensitive comma string write tool"):
            rendered = setup.build_gemini_agent_md("worker", {"description": "Worker", "tools": "Read, bash"}, "Body")
            self.assertIn(full_tools_line, rendered)

    def test_link_installs_readonly_prose_critic_across_all_hosts(self):
        self.requires_symlink_support()
        self.add_skills()
        self.add_agent(
            name="prose-critic",
            description="Cold-read prose critic",
            body="# Prose Critic\n\nBody text\n",
            tools=["Read", "Grep", "Glob"],
        )
        config = self.make_home()

        self.link(config)

        claude_path = self.agent_path(config, "claude", name="prose-critic")
        claude_meta, _ = self.fs.load_frontmatter(claude_path)
        self.assertEqual(claude_meta.get("tools"), ["Read", "Grep", "Glob"])
        self.assertNotIn("model", claude_meta)

        gemini_path = self.agent_path(config, "gemini", name="prose-critic") / "agent.md"
        gemini_meta, _ = self.fs.load_frontmatter(gemini_path)
        self.assertEqual(gemini_meta.get("tools"), ["read_file"])
        self.assertNotIn("model", gemini_meta)

        copilot_path = self.agent_path(config, "copilot", name="prose-critic")
        copilot_content = copilot_path.read_text(encoding="utf-8")
        self.assertIn("# source: agent-workflows", copilot_content)
        self.assertNotIn("tools:", copilot_content)
        self.assertNotIn("model:", copilot_content)
        copilot_meta, copilot_body = self.fs.load_frontmatter(copilot_path)
        self.assertEqual(copilot_meta.get("name"), "prose-critic")
        self.assertEqual(copilot_body.strip(), "# Prose Critic\n\nBody text")

        codex_path = self.agent_path(config, "codex", name="prose-critic")
        codex_text = codex_path.read_text(encoding="utf-8")
        self.assertIn("# source: agent-workflows", codex_text.splitlines()[:5])
        if tomllib is not None:
            parsed = tomllib.loads(codex_text)
            self.assertEqual(set(parsed), {"name", "description", "developer_instructions"})
            self.assertEqual(parsed["name"], "prose-critic")
            self.assertEqual(parsed["description"], "Cold-read prose critic")
            self.assertEqual(parsed["developer_instructions"], "# Prose Critic\n\nBody text")

    def test_link_installs_readonly_review_verifier_across_all_hosts(self):
        self.requires_symlink_support()
        self.add_skills()
        self.add_agent(
            name="review-verifier",
            description="Adversarial review verifier",
            body="# Review Verifier\n\nBody text\n",
            tools=["Read", "Grep", "Glob"],
        )
        config = self.make_home()

        self.link(config)

        claude_path = self.agent_path(config, "claude", name="review-verifier")
        claude_meta, _ = self.fs.load_frontmatter(claude_path)
        self.assertEqual(claude_meta.get("tools"), ["Read", "Grep", "Glob"])
        self.assertNotIn("model", claude_meta)

        gemini_path = self.agent_path(config, "gemini", name="review-verifier") / "agent.md"
        gemini_meta, _ = self.fs.load_frontmatter(gemini_path)
        self.assertEqual(gemini_meta.get("tools"), ["read_file"])
        self.assertNotIn("model", gemini_meta)

        copilot_path = self.agent_path(config, "copilot", name="review-verifier")
        copilot_content = copilot_path.read_text(encoding="utf-8")
        self.assertIn("# source: agent-workflows", copilot_content)
        self.assertNotIn("tools:", copilot_content)
        self.assertNotIn("model:", copilot_content)
        copilot_meta, copilot_body = self.fs.load_frontmatter(copilot_path)
        self.assertEqual(copilot_meta.get("name"), "review-verifier")
        self.assertEqual(copilot_body.strip(), "# Review Verifier\n\nBody text")

        codex_path = self.agent_path(config, "codex", name="review-verifier")
        codex_text = codex_path.read_text(encoding="utf-8")
        self.assertIn("# source: agent-workflows", codex_text.splitlines()[:5])
        if tomllib is not None:
            parsed = tomllib.loads(codex_text)
            self.assertEqual(set(parsed), {"name", "description", "developer_instructions"})
            self.assertEqual(parsed["name"], "review-verifier")
            self.assertEqual(parsed["description"], "Adversarial review verifier")
            self.assertEqual(parsed["developer_instructions"], "# Review Verifier\n\nBody text")

    def test_gemini_agent_md_keeps_native_models_and_drops_others(self):
        for native in ("inherit", "flash_lite", "flash", "pro"):
            with self.subTest(model=native):
                rendered = setup.build_gemini_agent_md("agent", {"description": "Desc", "model": native}, "Body")
                self.assertIn(f"\nmodel: {native}\n", rendered)

        for dropped in ("opus", "sonnet", "", "   "):
            with self.subTest(model=dropped):
                rendered = setup.build_gemini_agent_md("agent", {"description": "Desc", "model": dropped}, "Body")
                self.assertNotIn("\nmodel:", rendered)

    def test_gemini_agent_md_escapes_hostile_description_and_handles_empty_body(self):
        hostile = 'He said "hi" \\ line1\nline2\r\ttab\x01\x7f'
        rendered = setup.build_gemini_agent_md("fallback-name", {"name": "", "description": hostile}, "   \n  ")

        lines = rendered.splitlines()
        self.assertEqual(lines[0], "---")
        self.assertEqual(lines[1], "name: fallback-name")
        self.assertEqual(
            lines[2],
            r'description: "He said \"hi\" \\ line1\nline2\r\ttab\u0001\u007F"',
        )
        self.assertEqual(lines[-1], "---")
        self.assertTrue(rendered.endswith("---\n"))
        self.assertFalse(rendered.endswith("---\n\n"))

        missing_name = setup.build_gemini_agent_md("fallback-name", {"description": "Plain"}, "")
        self.assertIn("\nname: fallback-name\n", missing_name)
        self.assertTrue(missing_name.endswith("---\n"))

    def test_gemini_agent_replaces_existing_managed_symlink(self):
        self.requires_symlink_support()
        self.add_skills()
        agent_dir = self.add_agent()
        config = self.make_home(["gemini"])
        gemini_agents = self.agent_dir(config, "gemini")
        gemini_agents.mkdir(parents=True)
        target = gemini_agents / "orchestrate-step"

        for kind, link_source in (("valid", agent_dir), ("broken", self.repo_dir / "agents" / "missing")):
            with self.subTest(symlink=kind):
                if target.exists() or target.is_symlink():
                    self.fs.clean_target(target)
                os.symlink(link_source, target, target_is_directory=True)

                self.link(config)

                self.assertFalse(target.is_symlink())
                self.assertTrue(target.is_dir())
                self.assertTrue((target / setup.FileSystemManager.MARKER_FILE).exists())
                self.assertIn("subagent: true", (target / "agent.md").read_text(encoding="utf-8"))

    def test_unmanaged_gemini_agent_collision_respects_force(self):
        self.add_skills()
        self.add_agent()

        with self.subTest(kind="directory"):
            dir_config = self.make_home(["gemini"], home_name="home-dir")
            dir_collision = self.agent_path(dir_config, "gemini")
            dir_collision.mkdir(parents=True)
            (dir_collision / "agent.md").write_text("user-owned-dir", encoding="utf-8")

            output = self.link(dir_config)
            self.assertIn("Skipped unmanaged existing target", output)
            self.assertEqual((dir_collision / "agent.md").read_text(encoding="utf-8"), "user-owned-dir")
            self.assertFalse((dir_collision / setup.FileSystemManager.MARKER_FILE).exists())

            self.link(dir_config, force=True)
            self.assertTrue(dir_collision.is_dir())
            self.assertTrue((dir_collision / setup.FileSystemManager.MARKER_FILE).exists())
            self.assertIn("subagent: true", (dir_collision / "agent.md").read_text(encoding="utf-8"))

        with self.subTest(kind="file"):
            file_config = self.make_home(["gemini"], home_name="home-file")
            file_collision = self.agent_path(file_config, "gemini")
            file_collision.parent.mkdir(parents=True)
            file_collision.write_text("user-owned-file", encoding="utf-8")

            output = self.link(file_config)
            self.assertIn("Skipped unmanaged existing target", output)
            self.assertTrue(file_collision.is_file())
            self.assertEqual(file_collision.read_text(encoding="utf-8"), "user-owned-file")

            self.link(file_config, force=True)
            self.assertTrue(file_collision.is_dir())
            self.assertTrue((file_collision / setup.FileSystemManager.MARKER_FILE).exists())
            self.assertIn("subagent: true", (file_collision / "agent.md").read_text(encoding="utf-8"))

    def test_install_gemini_agent_wraps_oserror_in_workflow_setup_error(self):
        agent_dir = self.add_agent()
        target = self.root / "gemini-agents" / "orchestrate-step"

        with mock.patch.object(Path, "write_text", side_effect=OSError("disk full")):
            with self.assertRaises(setup.WorkflowSetupError):
                setup.install_gemini_agent(agent_dir, target, self.repo_dir, self.fs)

    def test_relink_cleans_orphaned_gemini_agent_directory(self):
        self.add_skills()
        self.add_agent(name="orchestrate-step", description="Initial")
        orphan_source = self.add_agent(name="removed-agent", description="Temporary")
        config = self.make_home(["gemini"])

        self.link(config)
        gemini_agents = self.agent_dir(config, "gemini")
        self.assertTrue((gemini_agents / "orchestrate-step" / "agent.md").is_file())
        self.assertTrue((gemini_agents / "removed-agent" / "agent.md").is_file())

        (self.agents_dir / "orchestrate-step" / "agent.md").write_text(
            "---\nname: orchestrate-step\ndescription: Updated\n---\n\n# Updated\n",
            encoding="utf-8",
        )
        self.fs.clean_target(orphan_source)

        self.link(config)

        self.assertFalse((gemini_agents / "removed-agent").exists())
        updated_content = (gemini_agents / "orchestrate-step" / "agent.md").read_text(encoding="utf-8")
        self.assertIn('description: "Updated"', updated_content)
        self.assertIn("# Updated", updated_content)

    def test_unlink_from_different_checkout_removes_other_checkout_symlinks(self):
        self.requires_symlink_support()
        other_repo = self.root / "other-agent-workflows"
        (other_repo / "setup.py").parent.mkdir(parents=True)
        (other_repo / "setup.py").write_text("# setup\n", encoding="utf-8")
        other_skills = other_repo / "skills"
        other_agents = other_repo / "agents"
        (other_skills / "demo").mkdir(parents=True)
        (other_skills / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: Demo\n---\n", encoding="utf-8")
        (other_agents / "orchestrate-step").mkdir(parents=True)
        (other_agents / "orchestrate-step" / "agent.md").write_text(
            "---\nname: orchestrate-step\ndescription: Step\n---\n", encoding="utf-8"
        )
        config = self.make_home(["claude"])

        self.run_quiet(setup.install_global, other_skills, config, self.fs)
        self.assertTrue((config.home / ".claude" / "skills" / "demo").is_symlink())
        self.assertTrue((config.home / ".claude" / "agents" / "orchestrate-step.md").is_symlink())

        # Unlink from self.repo_dir (a different checkout)
        self.unlink(config)

        self.assertEqual(list((config.home / ".claude" / "skills").iterdir()), [])
        self.assertEqual(list((config.home / ".claude" / "agents").iterdir()), [])


class ProjectCompilationTests(SetupTestCase):
    def test_compile_project_creates_cursor_and_windsurf_rules(self):
        self.add_skills()
        project = self.root / "project"
        project.mkdir()

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)

        cursor_rules = sorted((project / ".cursor" / "rules").glob("*.mdc"))
        windsurf_rules = sorted((project / ".windsurf" / "rules").glob("*.md"))
        cursor_content = (project / ".cursor" / "rules" / "skill-00.mdc").read_text(encoding="utf-8")
        windsurf_content = (project / ".windsurf" / "rules" / "skill-00.md").read_text(encoding="utf-8")

        self.assertEqual(len(cursor_rules), 17)
        self.assertEqual(len(windsurf_rules), 17)
        self.assertIn('description: "Test skill"', cursor_content)
        self.assertNotIn("globs:", cursor_content)
        self.assertIn("alwaysApply: false", cursor_content)
        self.assertIn("source: agent-workflows", cursor_content)
        self.assertTrue(windsurf_content.startswith("---\n"))
        self.assertIn("trigger: model_decision", windsurf_content)
        self.assertIn('description: "Test skill"', windsurf_content)
        self.assertIn("source: agent-workflows", windsurf_content)
        self.assertIn("# Skill 00", windsurf_content)

    def test_compile_project_clean_removes_managed_rules(self):
        self.add_skills()
        project = self.root / "project"
        project.mkdir()

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)
        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs, clean_only=True)

        self.assertEqual(list((project / ".cursor" / "rules").iterdir()), [])
        self.assertEqual(list((project / ".windsurf" / "rules").iterdir()), [])

    def test_compile_project_clean_removes_legacy_windsurf_rules_and_preserves_user(self):
        self.add_skills(count=1)
        project = self.root / "project"
        windsurf_dir = project / ".windsurf" / "rules"
        windsurf_dir.mkdir(parents=True)
        legacy_rule = windsurf_dir / "old-skill.md"
        legacy_rule.write_text("<!-- Source: agent-workflows -->\n# Old Skill\n\nBody\n", encoding="utf-8")
        user_rule = windsurf_dir / "user.md"
        user_rule.write_text("# User Rule\n", encoding="utf-8")

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs, clean_only=True)

        self.assertFalse(legacy_rule.exists())
        self.assertTrue(user_rule.exists())

    def test_compile_project_clean_preserves_unmanaged_rules(self):
        self.add_skills()
        project = self.root / "project"
        cursor_dir = project / ".cursor" / "rules"
        windsurf_dir = project / ".windsurf" / "rules"
        cursor_dir.mkdir(parents=True)
        windsurf_dir.mkdir(parents=True)
        cursor_user_file = cursor_dir / "user.mdc"
        windsurf_user_file = windsurf_dir / "user.md"
        cursor_user_file.write_text("user-owned", encoding="utf-8")
        windsurf_user_file.write_text("user-owned", encoding="utf-8")

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs, clean_only=True)

        self.assertTrue(cursor_user_file.exists())
        self.assertTrue(windsurf_user_file.exists())

    def test_compile_project_aborts_on_unmanaged_collision_without_changes(self):
        self.add_skill("skill-00")
        project = self.root / "project"
        cursor_dir = project / ".cursor" / "rules"
        windsurf_dir = project / ".windsurf" / "rules"
        cursor_dir.mkdir(parents=True)
        windsurf_dir.mkdir(parents=True)
        cursor_collision = cursor_dir / "skill-00.mdc"
        windsurf_collision = windsurf_dir / "skill-00.md"
        cursor_collision.write_text("user-owned", encoding="utf-8")
        windsurf_collision.write_text("user-owned", encoding="utf-8")

        with self.assertRaises(setup.WorkflowSetupError):
            setup.compile_project(self.skills_dir, project, self.fs)

        self.assertEqual(cursor_collision.read_text(encoding="utf-8"), "user-owned")
        self.assertEqual(windsurf_collision.read_text(encoding="utf-8"), "user-owned")

    def test_compile_project_force_replaces_unmanaged_collision(self):
        self.add_skill("skill-00")
        project = self.root / "project"
        cursor_dir = project / ".cursor" / "rules"
        windsurf_dir = project / ".windsurf" / "rules"
        cursor_dir.mkdir(parents=True)
        windsurf_dir.mkdir(parents=True)
        cursor_collision = cursor_dir / "skill-00.mdc"
        windsurf_collision = windsurf_dir / "skill-00.md"
        cursor_collision.write_text("user-owned", encoding="utf-8")
        windsurf_collision.write_text("user-owned", encoding="utf-8")

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs, force=True)

        cursor_content = cursor_collision.read_text(encoding="utf-8")
        windsurf_content = windsurf_collision.read_text(encoding="utf-8")
        self.assertIn("source: agent-workflows", cursor_content)
        self.assertIn("trigger: model_decision", windsurf_content)
        self.assertIn("source: agent-workflows", windsurf_content)
        self.assertNotIn("user-owned", cursor_content)
        self.assertNotIn("user-owned", windsurf_content)

    def test_compile_project_inlines_extra_skill_docs(self):
        skill = self.add_skill("skill-00")
        (skill / "rubric.md").write_text("Rubric text\n", encoding="utf-8")
        project = self.root / "project"
        project.mkdir()

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)

        for rule in (project / ".cursor" / "rules" / "skill-00.mdc", project / ".windsurf" / "rules" / "skill-00.md"):
            self.assertIn("Rubric text", rule.read_text(encoding="utf-8"))

    def test_compile_project_inlines_sibling_doc_once_when_referenced_multiple_times(self):
        other = self.add_skill("other-skill")
        (other / "shared.md").write_text("## Shared Checklist\n\nShared body\n", encoding="utf-8")
        consumer = self.add_skill("consumer-skill")
        (consumer / "SKILL.md").write_text(
            "---\nname: consumer-skill\ndescription: Consumer\n---\n\n"
            "See `../other-skill/shared.md` first, and also `../other-skill/shared.md` again.\n",
            encoding="utf-8",
        )
        project = self.root / "project"
        project.mkdir()

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)

        for rule in (
            project / ".cursor" / "rules" / "consumer-skill.mdc",
            project / ".windsurf" / "rules" / "consumer-skill.md",
        ):
            content = rule.read_text(encoding="utf-8")
            self.assertEqual(content.count("## Shared Checklist"), 1)
            self.assertEqual(content.count("Shared body"), 1)

    def test_compile_project_raises_on_missing_sibling_doc(self):
        self.add_skill("other-skill")
        consumer = self.add_skill("consumer-skill")
        (consumer / "SKILL.md").write_text(
            "---\nname: consumer-skill\ndescription: Consumer\n---\n\n"
            "See `../other-skill/missing.md`.\n",
            encoding="utf-8",
        )
        project = self.root / "project"
        project.mkdir()

        with self.assertRaises(setup.WorkflowSetupError) as ctx:
            self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)

        self.assertIn("missing sibling doc", str(ctx.exception))

    def test_compile_project_rejects_sibling_doc_symlink_escaping_skills_dir(self):
        self.requires_symlink_support()
        outside = self.root / "secret.md"
        outside.write_text("TOP SECRET", encoding="utf-8")
        other = self.add_skill("other-skill")
        os.symlink(outside, other / "escape.md")
        consumer = self.add_skill("consumer-skill")
        (consumer / "SKILL.md").write_text(
            "---\nname: consumer-skill\ndescription: Consumer\n---\n\n"
            "See `../other-skill/escape.md`.\n",
            encoding="utf-8",
        )
        project = self.root / "project"
        project.mkdir()

        with self.assertRaises(setup.WorkflowSetupError) as ctx:
            self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)

        self.assertIn("outside skills directory", str(ctx.exception))
        self.assertFalse((project / ".cursor" / "rules" / "consumer-skill.mdc").exists())

    def test_compile_project_real_repo_inlines_canonical_review_guidelines_once(self):
        repo_skills = Path(setup.__file__).resolve().parent / "skills"
        project = self.root / "real-project"
        project.mkdir()

        self.run_quiet(setup.compile_project, repo_skills, project, self.fs)

        for rule in (
            project / ".cursor" / "rules" / "review-branch.mdc",
            project / ".windsurf" / "rules" / "review-branch.md",
        ):
            with self.subTest(skill="review-branch", rule=rule.name):
                content = rule.read_text(encoding="utf-8")
                self.assertEqual(content.count("## Code Review Principles & Guidelines"), 1)
                self.assertIn("#### 3) Security", content)
                self.assertIn("#### 11) Change-Level Test Quality & Documentation", content)
                self.assertLess(
                    content.index("## Verdict Rules"),
                    content.index("## Code Review Principles & Guidelines"),
                )
        self.assertFalse((project / ".cursor" / "rules" / "review-pr.mdc").exists())
        self.assertFalse((project / ".windsurf" / "rules" / "review-pr.md").exists())

    def test_compile_project_skips_excluded_subagent_skills_and_cleans_old_rules(self):
        self.add_skill("skill-00")
        self.add_skill("orchestrate")
        self.add_skill("review-pr")
        project = self.root / "project"
        project.mkdir()
        for rel in (
            ".cursor/rules/orchestrate.mdc",
            ".cursor/rules/review-pr.mdc",
            ".windsurf/rules/review-pr.md",
        ):
            old_rule = project / rel
            old_rule.parent.mkdir(parents=True, exist_ok=True)
            old_rule.write_text("---\nsource: agent-workflows\n---\n", encoding="utf-8")

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)

        self.assertTrue((project / ".cursor" / "rules" / "skill-00.mdc").exists())
        self.assertFalse((project / ".cursor" / "rules" / "orchestrate.mdc").exists())
        self.assertFalse((project / ".windsurf" / "rules" / "orchestrate.md").exists())
        self.assertFalse((project / ".cursor" / "rules" / "review-pr.mdc").exists())
        self.assertFalse((project / ".windsurf" / "rules" / "review-pr.md").exists())

    def test_compile_project_refreshes_managed_rules(self):
        self.add_skill("skill-00", "Original description")
        project = self.root / "project"
        project.mkdir()

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)
        cursor_file = project / ".cursor" / "rules" / "skill-00.mdc"
        self.assertIn('description: "Original description"', cursor_file.read_text(encoding="utf-8"))

        skill_file = self.skills_dir / "skill-00" / "SKILL.md"
        skill_file.write_text(
            "---\nname: skill-00\ndescription: Updated description\n---\n\n# skill-00\n\nUpdated body\n",
            encoding="utf-8",
        )

        self.run_quiet(setup.compile_project, self.skills_dir, project, self.fs)
        updated_content = cursor_file.read_text(encoding="utf-8")
        self.assertIn('description: "Updated description"', updated_content)
        self.assertIn("Updated body", updated_content)

    def test_compile_project_real_repo_compiles_write_prose_with_inline_profiles_and_fallback(self):
        repo_skills = Path(setup.__file__).resolve().parent / "skills"
        project = self.root / "real-write-prose-project"
        project.mkdir()

        self.run_quiet(setup.compile_project, repo_skills, project, self.fs)

        for rule in (
            project / ".cursor" / "rules" / "write-prose.mdc",
            project / ".windsurf" / "rules" / "write-prose.md",
        ):
            with self.subTest(rule=rule.name):
                self.assertTrue(rule.is_file())
                content = rule.read_text(encoding="utf-8")
                for profile in ("pr-handover", "review-comment", "plan-rfc", "repo-doc", "short-msg"):
                    self.assertIn(f"`{profile}`", content)
                self.assertIn("setup.py project", content)
                self.assertIn("Single-thread fallback", content)
                self.assertNotIn("../", content)


class InstallRefTests(SetupTestCase):
    def git(self, cwd, *args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "tag.gpgSign=false", "-c", "commit.gpgSign=false", "-C", str(cwd), *args],
            check=True, capture_output=True,
        )

    def make_origin(self):
        origin = self.root / "origin"
        (origin / "skills" / "first").mkdir(parents=True)
        (origin / "agents" / "worker").mkdir(parents=True)
        (origin / "agents" / "worker" / "agent.md").write_text("---\nname: worker\n---\n", encoding="utf-8")
        (origin / "skills" / "first" / "SKILL.md").write_text("---\nname: first\n---\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(origin)], check=True)
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "one")
        self.git(origin, "tag", "v1")
        return origin

    def make_config(self):
        config = setup.AppConfig(home_dir=self.root / "home")
        (config.home / ".claude").mkdir(parents=True)
        return config

    def test_install_ref_checks_out_tag_detached_and_links_skills(self):
        self.requires_symlink_support()
        origin = self.make_origin()
        config = self.make_config()

        self.run_quiet(setup.install_ref, str(origin), "v1", config, self.fs)

        link = config.home / ".claude" / "skills" / "first"
        self.assertEqual(link.resolve(), (config.install_dir / "skills" / "first").resolve())
        head = subprocess.run(
            ["git", "-C", str(config.install_dir), "symbolic-ref", "-q", "HEAD"], capture_output=True
        )
        self.assertNotEqual(head.returncode, 0)

    def test_install_ref_with_new_tag_updates_checkout_and_links(self):
        self.requires_symlink_support()
        origin = self.make_origin()
        config = self.make_config()
        self.run_quiet(setup.install_ref, str(origin), "v1", config, self.fs)

        (origin / "skills" / "second").mkdir()
        (origin / "skills" / "second" / "SKILL.md").write_text("---\nname: second\n---\n", encoding="utf-8")
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "two")
        self.git(origin, "tag", "v2")
        self.run_quiet(setup.install_ref, str(origin), "v2", config, self.fs)

        self.assertTrue((config.install_dir / "skills" / "second").is_dir())
        self.assertTrue((config.home / ".claude" / "skills" / "second").exists())

    def test_install_ref_picks_up_a_moved_annotated_tag(self):
        origin = self.make_origin()
        config = self.make_config()
        self.git(origin, "tag", "-a", "-f", "v1", "-m", "v1")
        self.run_quiet(setup.install_ref, str(origin), "v1", config, self.fs)

        (origin / "skills" / "second").mkdir()
        (origin / "skills" / "second" / "SKILL.md").write_text("---\nname: second\n---\n", encoding="utf-8")
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "two")
        self.git(origin, "tag", "-a", "-f", "v1", "-m", "v1")
        self.run_quiet(setup.install_ref, str(origin), "v1", config, self.fs)

        self.assertTrue((config.install_dir / "skills" / "second").is_dir())

    def test_install_ref_reports_skipped_unmanaged_entries(self):
        origin = self.make_origin()
        config = self.make_config()
        (config.home / ".claude" / "skills" / "first").mkdir(parents=True)

        output = self.capture_stdout(setup.install_ref, str(origin), "v1", config, self.fs)[1]

        self.assertIn("skipped as unmanaged", output)

    def test_install_without_ref_checks_out_newest_version_tag(self):
        origin = self.make_origin()
        config = self.make_config()
        self.git(origin, "tag", "-d", "v1")
        self.git(origin, "tag", "v0.1.9")
        (origin / "skills" / "second").mkdir()
        (origin / "skills" / "second" / "SKILL.md").write_text("---\nname: second\n---\n", encoding="utf-8")
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "two")
        self.git(origin, "tag", "v0.1.10")

        output = self.capture_stdout(setup.install_ref, str(origin), None, config, self.fs)[1]

        self.assertIn("Installed v0.1.10", output)
        self.assertTrue((config.install_dir / "skills" / "second").is_dir())

    def test_install_without_ref_picks_up_a_tag_added_since_last_install(self):
        origin = self.make_origin()
        config = self.make_config()
        self.run_quiet(setup.install_ref, str(origin), None, config, self.fs)

        (origin / "skills" / "second").mkdir()
        (origin / "skills" / "second" / "SKILL.md").write_text("---\nname: second\n---\n", encoding="utf-8")
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "two")
        self.git(origin, "tag", "v2")
        self.run_quiet(setup.install_ref, str(origin), None, config, self.fs)

        self.assertTrue((config.install_dir / "skills" / "second").is_dir())

    def test_install_without_ref_fails_when_origin_has_no_release_tags(self):
        origin = self.make_origin()
        config = self.make_config()
        self.git(origin, "tag", "-d", "v1")

        with self.assertRaises(setup.WorkflowSetupError):
            self.run_quiet(setup.install_ref, str(origin), None, config, self.fs)

    def test_install_ref_rejects_unknown_tag(self):
        origin = self.make_origin()
        config = self.make_config()

        with self.assertRaises(setup.WorkflowSetupError):
            self.run_quiet(setup.install_ref, str(origin), "v9", config, self.fs)

    def test_install_ref_executes_checked_out_tag_setup_py(self):
        origin = self.make_origin()
        config = self.make_config()
        (origin / "setup.py").write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "marker = Path(os.environ['HOME']) / 'v2-sentinel.txt'\n"
            "marker.write_text(' '.join(sys.argv[1:]) + '|' + os.environ.get('USERPROFILE', ''), encoding='utf-8')\n"
            "print('v2-setup-ran')\n",
            encoding="utf-8",
        )
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "add v2 setup")
        self.git(origin, "tag", "v2")

        _, output = self.capture_stdout(setup.install_ref, str(origin), "v2", config, self.fs, force=True)

        sentinel = config.home / "v2-sentinel.txt"
        self.assertTrue(sentinel.exists())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), f"link --force|{config.home}")
        self.assertIn("v2-setup-ran", output)

    def test_install_ref_raises_when_checked_out_setup_py_fails(self):
        origin = self.make_origin()
        config = self.make_config()
        (origin / "setup.py").write_text(
            "import sys\n"
            "print('boom', file=sys.stderr)\n"
            "sys.exit(2)\n",
            encoding="utf-8",
        )
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "failing setup")
        self.git(origin, "tag", "v2")

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            with self.assertRaises(setup.WorkflowSetupError) as ctx:
                self.run_quiet(setup.install_ref, str(origin), "v2", config, self.fs)

        self.assertIn("exit 2", str(ctx.exception))
        self.assertIn("boom", err_buf.getvalue())


class MainCliTests(SetupTestCase):
    def run_main(self, argv, fake_repo=None):
        stdout = io.StringIO()
        stderr = io.StringIO()
        patches = [mock.patch("sys.argv", ["setup.py", *argv])]
        if fake_repo is not None:
            patches.append(mock.patch.object(setup, "__file__", str(fake_repo / "setup.py")))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            setup.main()
        return stdout.getvalue(), stderr.getvalue()

    def test_main_link_and_link_force_and_skipped_warning(self):
        with mock.patch("setup.install_global", return_value=2) as mock_install:
            out, _ = self.run_main(["link"])
            mock_install.assert_called_once()
            self.assertFalse(mock_install.call_args.kwargs["force"])
            self.assertIn("2 entries were skipped as unmanaged", out)

        with mock.patch("setup.install_global", return_value=0) as mock_install:
            out, _ = self.run_main(["link", "--force"])
            mock_install.assert_called_once()
            self.assertTrue(mock_install.call_args.kwargs["force"])
            self.assertNotIn("skipped as unmanaged", out)

    def test_main_install_dispatches_ref_and_force(self):
        fake_git = mock.Mock(stdout="https://example.com/repo.git\n")
        with mock.patch("setup.subprocess.run", return_value=fake_git), mock.patch("setup.install_ref") as mock_ref:
            self.run_main(["install", "--ref", "v1.2.3", "--force"])
            mock_ref.assert_called_once()
            args, kwargs = mock_ref.call_args
            self.assertEqual(args[0], "https://example.com/repo.git")
            self.assertEqual(args[1], "v1.2.3")
            self.assertTrue(kwargs["force"])

    def test_main_install_fails_without_origin_remote(self):
        fake_git = mock.Mock(stdout="")
        with mock.patch("setup.subprocess.run", return_value=fake_git):
            with self.assertRaises(SystemExit) as ctx:
                self.run_main(["install"])
        self.assertEqual(ctx.exception.code, 1)

    def test_main_unlink_dispatches(self):
        with mock.patch("setup.uninstall_global") as mock_uninstall:
            self.run_main(["unlink"])
            mock_uninstall.assert_called_once()

    def test_main_project_dispatches_flags(self):
        with mock.patch("setup.compile_project") as mock_compile:
            self.run_main(["project", "--path", "/tmp/proj", "--clean", "--force"])
            mock_compile.assert_called_once()
            args, kwargs = mock_compile.call_args
            self.assertEqual(args[1], Path("/tmp/proj"))
            self.assertTrue(kwargs["clean_only"])
            self.assertTrue(kwargs["force"])

    def test_main_exits_when_skills_dir_missing(self):
        empty_repo = self.root / "empty-repo"
        empty_repo.mkdir()
        with self.assertRaises(SystemExit) as ctx:
            self.run_main(["link"], fake_repo=empty_repo)
        self.assertEqual(ctx.exception.code, 1)

    def test_main_exits_one_on_workflow_setup_error(self):
        with mock.patch("setup.install_global", side_effect=setup.WorkflowSetupError("failed")):
            with self.assertRaises(SystemExit) as ctx:
                self.run_main(["link"])
        self.assertEqual(ctx.exception.code, 1)


class OrphanCleanupTests(SetupTestCase):
    def test_sync_target_directory_removes_orphaned_managed_targets_only(self):
        self.requires_symlink_support()
        active_skill = self.add_skill("active")
        target_dir = self.root / "target"
        target_dir.mkdir()
        active_target = target_dir / "active"
        orphan_target = target_dir / "orphan"
        unmanaged_target = target_dir / "user"
        os.symlink(active_skill, active_target, target_is_directory=True)
        orphan_target.mkdir()
        (orphan_target / setup.FileSystemManager.MARKER_FILE).touch()
        unmanaged_target.mkdir()
        (unmanaged_target / "README.md").write_text("user-owned", encoding="utf-8")

        self.run_quiet(setup.sync_target_directory, target_dir, {"active"}, self.repo_dir, self.fs)

        self.assertTrue(active_target.exists())
        self.assertFalse(orphan_target.exists())
        self.assertTrue((unmanaged_target / "README.md").exists())

    def test_sync_target_directory_uses_explicit_names_not_skills_folder(self):
        self.add_skill("active")
        self.add_skill("orphan")
        target_dir = self.root / "target"
        target_dir.mkdir()
        for name in ("active", "orphan"):
            (target_dir / name).mkdir()
            (target_dir / name / setup.FileSystemManager.MARKER_FILE).touch()

        self.run_quiet(setup.sync_target_directory, target_dir, {"active"}, self.repo_dir, self.fs)

        self.assertTrue((target_dir / "active").exists())
        self.assertFalse((target_dir / "orphan").exists())

    def test_sync_target_directory_strips_suffix_against_explicit_names(self):
        self.add_skill("active")
        target_dir = self.root / "copilot"
        target_dir.mkdir()
        active_file = target_dir / "active.agent.md"
        orphan_file = target_dir / "orphan.agent.md"
        active_file.write_text(setup.FileSystemManager.SIGNATURE_COMMENT + "active", encoding="utf-8")
        orphan_file.write_text(setup.FileSystemManager.SIGNATURE_COMMENT + "orphan", encoding="utf-8")

        self.run_quiet(setup.sync_target_directory, target_dir, {"active"}, self.repo_dir, self.fs, file_suffix=".agent.md")

        self.assertTrue(active_file.exists())
        self.assertFalse(orphan_file.exists())


class RegistryDescriptionSyncTests(unittest.TestCase):
    """AGENTS.md declares frontmatter `description` authoritative; these guard the mirrors of it."""

    AGENTS_ROW = re.compile(r"^\|\s*\*\*`([a-z0-9-]+)`\*\*\s*\|[^|]*\|\s*(.+?)\s*\|[^|]*\|\s*$")
    BULLET = re.compile(r"^\*\s+\*\*`([a-z0-9-]+)`\*\*:\s*(.+?)\s*$")
    STATED_COUNT = re.compile(r"the (\d+) core skills")

    def setUp(self):
        self.repo = Path(setup.__file__).resolve().parent

    def read_text(self, filename):
        return (self.repo / filename).read_text(encoding="utf-8")

    def read_lines(self, filename):
        return self.read_text(filename).splitlines()

    def frontmatter_descriptions(self):
        fs = setup.FileSystemManager()
        descriptions = {}
        for skill_md in sorted((self.repo / "skills").glob("*/SKILL.md")):
            metadata, _ = fs.load_frontmatter(skill_md)
            descriptions[skill_md.parent.name] = metadata.get("description")
        return descriptions

    def matched_descriptions(self, filename, pattern):
        matches = (pattern.match(line) for line in self.read_lines(filename))
        return {match.group(1): match.group(2) for match in matches if match}

    def assert_mirror_matches(self, mirror, mirrored, expected):
        """Compares one skill per subTest so a failure names the skill and prints both strings."""
        for name, description in expected.items():
            with self.subTest(skill=name, mirror=mirror):
                self.assertEqual(mirrored[name], description)

    def test_frontmatter_description_matches_agents_table_and_readme_index(self):
        frontmatter = self.frontmatter_descriptions()
        agents = self.matched_descriptions("AGENTS.md", self.AGENTS_ROW)
        readme = self.matched_descriptions("README.md", self.BULLET)

        self.assertEqual(sorted(agents), sorted(frontmatter))
        self.assertEqual(sorted(readme), sorted(frontmatter))
        self.assert_mirror_matches("AGENTS.md", agents, frontmatter)
        self.assert_mirror_matches("README.md", readme, frontmatter)

    def test_lifecycle_describes_every_skill_by_bullet_or_by_name(self):
        frontmatter = self.frontmatter_descriptions()
        lifecycle = self.matched_descriptions("LIFECYCLE.md", self.BULLET)
        prose = self.read_text("LIFECYCLE.md")

        self.assertEqual([name for name in lifecycle if name not in frontmatter], [])
        self.assert_mirror_matches("LIFECYCLE.md", lifecycle, {name: frontmatter[name] for name in lifecycle})
        # Skills carried by narrative prose rather than a bullet count either emphasis form.
        unbulleted = sorted(set(frontmatter) - set(lifecycle))
        self.assertEqual([name for name in unbulleted if f"`{name}`" not in prose], [])

    def test_agents_registry_states_the_actual_skill_count(self):
        skill_count = len(self.frontmatter_descriptions())
        stated = [int(match.group(1)) for match in self.STATED_COUNT.finditer(self.read_text("AGENTS.md"))]

        self.assertEqual(stated, [skill_count])
if __name__ == "__main__":
    unittest.main()

