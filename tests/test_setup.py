import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import setup
from tests.skill_frontmatter import parse_skill

# How older versions marked the files they copied.
SIGNATURE_COMMENT = "<!-- Source: agent-workflows -->\n"


class SetupTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo_dir = self.root / "agent-workflows"
        self.skills_dir = self.repo_dir / "skills"
        self.skills_dir.mkdir(parents=True)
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
        target.write_text(SIGNATURE_COMMENT + "body", encoding="utf-8")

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

        installed = self.run_quiet(self.fs.link_or_copy, source, target, self.repo_dir)

        self.assertTrue(installed)
        self.assertTrue(target.is_symlink())
        self.assert_same_path(target.resolve(), source)

    def test_existing_managed_target_is_replaced(self):
        self.requires_symlink_support()
        old_source = self.add_skill("old-source")
        new_source = self.add_skill("new-source")
        target = self.root / "target"
        os.symlink(old_source, target, target_is_directory=True)

        installed = self.run_quiet(self.fs.link_or_copy, new_source, target, self.repo_dir)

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

        installed = self.run_quiet(self.fs.link_or_copy, source, target, self.repo_dir, force=True)

        self.assertTrue(installed)
        self.assertTrue(target.is_symlink())
        self.assert_same_path(target.resolve(), source)

    def test_symlink_failure_falls_back_to_directory_copy_with_marker(self):
        source = self.add_skill("copy-source")
        target = self.root / "copied-target"

        with mock.patch("setup.os.symlink", side_effect=OSError("no symlink")):
            installed = self.run_quiet(self.fs.link_or_copy, source, target, self.repo_dir)

        self.assertTrue(installed)
        self.assertTrue(target.is_dir())
        self.assertTrue((target / setup.FileSystemManager.MARKER_FILE).exists())
        self.assertTrue((target / "SKILL.md").exists())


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

    def test_install_global_copilot_installs_skill_directories(self):
        self.add_skills()
        config = self.make_copilot_home()

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        installed = list((config.home / ".copilot" / "skills").iterdir())
        self.assertEqual(len(installed), 17)
        self.assertTrue(all(self.fs.is_managed_target(item, self.repo_dir) for item in installed))
        self.assertFalse((config.home / ".copilot" / "agents").exists())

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


OWN_MANIFEST = '{"name": "agent-workflows"}'


class OldInstallCleanupTests(SetupTestCase):
    """`link` and `unlink` both remove what older versions installed and keep the user's own files."""

    def make_checkout(self, name, agents_dir, manifest=None):
        checkout = self.root / name
        (checkout / "skills" / "demo").mkdir(parents=True)
        (checkout / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
        (checkout / "setup.py").write_text("# setup\n", encoding="utf-8")
        if agents_dir:
            (checkout / "agents" / "orchestrate-step").mkdir(parents=True)
            (checkout / "agents" / "orchestrate-step" / "agent.md").write_text("# Agent\n", encoding="utf-8")
        if manifest is not None:
            (checkout / ".claude-plugin").mkdir()
            (checkout / ".claude-plugin" / "plugin.json").write_text(manifest, encoding="utf-8")
        return checkout

    def add_old_install(self, home):
        """Creates every form older versions installed, plus user files beside them; returns (managed, user files)."""
        claude = home / ".claude" / "agents"
        gemini = home / ".gemini" / "config" / "agents"
        copilot = home / ".copilot" / "agents"
        codex = home / ".codex" / "agents"
        windsurf = home / ".windsurf" / "skills"
        for path in (claude, gemini, copilot, codex, windsurf):
            path.mkdir(parents=True)

        old = self.make_checkout("old-checkout", agents_dir=True)
        updated = self.make_checkout("updated-checkout", agents_dir=False, manifest=OWN_MANIFEST)
        links = {
            claude / "from-this-checkout.md": self.repo_dir / "agents" / "orchestrate-step" / "agent.md",
            claude / "from-old-checkout.md": old / "agents" / "orchestrate-step" / "agent.md",
            claude / "from-updated-checkout.md": updated / "agents" / "orchestrate-step" / "agent.md",
            gemini / "from-updated-checkout": updated / "agents" / "orchestrate-step",
            windsurf / "linked": self.skills_dir / "skill-00",
            windsurf / "removed-skill": self.skills_dir / "removed-skill",
            windsurf / "from-updated-checkout": updated / "skills" / "demo",
        }
        for link, target in links.items():
            os.symlink(target, link)
        generated = {
            claude / "copied.md": "---\n# source: agent-workflows\nname: x\n---\n",
            copilot / "orchestrate-step.agent.md": "---\n# source: agent-workflows\nname: x\n---\n",
            copilot / "legacy.agent.md": SIGNATURE_COMMENT + "legacy",
            codex / "orchestrate-step.toml": '# source: agent-workflows\nname = "x"\n',
        }
        for path, content in generated.items():
            path.write_text(content, encoding="utf-8")
        copies = [gemini / "orchestrate-step", windsurf / "copied"]
        for path in copies:
            path.mkdir()
            (path / setup.FileSystemManager.MARKER_FILE).touch()

        user_files = [
            claude / "mine.md",
            gemini / "mine" / "agent.md",
            copilot / "mine.agent.md",
            codex / "mine.toml",
            windsurf / "mine" / "SKILL.md",
        ]
        for path in user_files:
            path.parent.mkdir(exist_ok=True)
            path.write_text("user-owned", encoding="utf-8")
        user_link = claude / "my-link.md"
        os.symlink(self.root / "notes" / "agents" / "gone" / "agent.md", user_link)
        return [*links, *generated, *copies], user_files, user_link

    def test_link_and_unlink_remove_old_installs_and_keep_user_files(self):
        self.requires_symlink_support()
        self.add_skills(count=2)
        for command in (setup.install_global, setup.uninstall_global):
            with self.subTest(command=command.__name__), tempfile.TemporaryDirectory(dir=self.root) as home:
                config = setup.AppConfig(home_dir=Path(home))
                managed, user_files, user_link = self.add_old_install(config.home)

                self.run_quiet(command, self.skills_dir, config, self.fs)

                self.assertEqual([str(item) for item in managed if os.path.lexists(item)], [])
                for user_file in user_files:
                    self.assertEqual(user_file.read_text(encoding="utf-8"), "user-owned")
                self.assertTrue(user_link.is_symlink())
                for checkout in ("old-checkout", "updated-checkout"):
                    shutil.rmtree(self.root / checkout)

    def test_link_creates_nothing_in_old_locations(self):
        self.add_skills(count=2)
        config = setup.AppConfig(home_dir=self.root / "home")
        for host in (".claude", ".gemini/config", ".copilot", ".codex", ".cursor", ".windsurf"):
            (config.home / host).mkdir(parents=True)

        self.run_quiet(setup.install_global, self.skills_dir, config, self.fs)

        self.assertEqual([str(path) for path in config.cleanup_paths if path.exists()], [])
        self.assertEqual(list((config.home / ".windsurf").iterdir()), [])
        for target in config.targets:
            self.assertEqual({item.name for item in target.path.iterdir()}, {"skill-00", "skill-01"})

    def test_link_and_unlink_remove_only_skill_links_into_agent_workflows_checkouts(self):
        self.requires_symlink_support()
        for name, agents_dir, manifest, removed in (
            ("with-agents", True, None, True),
            ("with-manifest", False, OWN_MANIFEST, True),
            ("no-manifest", False, None, False),
            ("other-plugin", False, '{"name": "other-plugin"}', False),
            ("invalid-manifest", False, "{", False),
            ("non-object-manifest", False, "[]", False),
        ):
            checkout = self.make_checkout(name, agents_dir=agents_dir, manifest=manifest)
            for command in (setup.install_global, setup.uninstall_global):
                with self.subTest(checkout=name, command=command.__name__):
                    config = setup.AppConfig(home_dir=self.root / f"home-{name}-{command.__name__}")
                    link = config.home / ".claude" / "skills" / "demo"
                    link.parent.mkdir(parents=True)
                    os.symlink(checkout / "skills" / "demo", link)

                    self.run_quiet(command, self.skills_dir, config, self.fs)

                    self.assertEqual(link.is_symlink(), not removed)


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

    def test_main_link_from_the_install_dir_prints_the_new_commands(self):
        # The previous `setup.py install` updates by running the new release's `link` from there.
        home = self.root / "home"
        install_dir = home / ".local" / "share" / "agent-workflows"
        (install_dir / "skills").mkdir(parents=True)
        with mock.patch("setup.install_global", return_value=0), mock.patch("setup.Path.home", return_value=home):
            from_install_dir, _ = self.run_main(["link"], fake_repo=install_dir)
            from_checkout, _ = self.run_main(["link"], fake_repo=self.repo_dir)

        self.assertIn(f"{install_dir.resolve() / 'setup.py'} unlink", from_install_dir)
        self.assertNotIn("plugin install", from_checkout)

    def test_install_prints_every_command_and_changes_nothing(self):
        script = Path(setup.__file__).resolve()
        home = self.root / "home"
        for host in (".claude", ".codex", ".copilot", ".cursor"):
            (home / host).mkdir(parents=True)
        before = sorted(home.rglob("*"))

        for flags in ([], ["--ref", "v1", "--force"]):
            with self.subTest(flags=flags):
                result = subprocess.run(
                    [sys.executable, str(script), "install", *flags],
                    # An empty PATH proves no git runs.
                    env={**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PATH": ""},
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"python3 {script} unlink", result.stdout)
                self.assertIn(setup.README_URL, result.stdout)
                self.assertEqual("are ignored" in result.stdout, bool(flags))
                for host, commands in setup.INSTALL_COMMANDS:
                    self.assertIn(host, result.stdout)
                    for command in commands:
                        self.assertIn(command, result.stdout)
                self.assertEqual(sorted(home.rglob("*")), before)

    def test_project_is_an_unknown_command(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_main(["project"])
        self.assertEqual(ctx.exception.code, 2)

    def test_main_unlink_dispatches(self):
        with mock.patch("setup.uninstall_global") as mock_uninstall:
            self.run_main(["unlink"])
            mock_uninstall.assert_called_once()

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


class RegistryDescriptionSyncTests(unittest.TestCase):
    """AGENTS.md declares frontmatter `description` authoritative; human docs cover every skill."""

    AGENTS_ROW = re.compile(r"^\|\s*\*\*`([a-z0-9-]+)`\*\*\s*\|[^|]*\|\s*(.+?)\s*\|[^|]*\|\s*$")
    DOCS_SKILL_ROW = re.compile(r"^\|\s*\*\*`([a-z0-9-]+)`\*\*\s*\|[^|]*\|\s*\[SKILL\.md\]\(\.\./skills/([a-z0-9-]+)/SKILL\.md\)\s*\|\s*$")
    README_SKILLS_TABLE_ROW = re.compile(r"^\|\s*(?!Phase\s*\||:---)[^|]+\|\s*((?:`[a-z0-9-]+`(?:,\s*)?)+)\s*\|\s*$")
    STATED_COUNT = re.compile(r"the (\d+) core skills")

    def setUp(self):
        self.repo = Path(setup.__file__).resolve().parent

    def read_text(self, filename):
        return (self.repo / filename).read_text(encoding="utf-8")

    def read_lines(self, filename):
        return self.read_text(filename).splitlines()

    def frontmatter_descriptions(self):
        descriptions = {}
        for skill_md in sorted((self.repo / "skills").glob("*/SKILL.md")):
            metadata, _ = parse_skill(skill_md.read_text(encoding="utf-8"))
            descriptions[skill_md.parent.name] = metadata["description"]
        return descriptions

    def matched_descriptions(self, filename, pattern):
        matches = (pattern.match(line) for line in self.read_lines(filename))
        return {match.group(1): match.group(2) for match in matches if match}

    def assert_mirror_matches(self, mirror, mirrored, expected):
        """Compares one skill per subTest so a failure names the skill and prints both strings."""
        for name, description in expected.items():
            with self.subTest(skill=name, mirror=mirror):
                self.assertEqual(mirrored[name], description)

    def test_frontmatter_description_matches_agents_table(self):
        frontmatter = self.frontmatter_descriptions()
        agents = self.matched_descriptions("AGENTS.md", self.AGENTS_ROW)

        self.assertEqual(sorted(agents), sorted(frontmatter))
        self.assert_mirror_matches("AGENTS.md", agents, frontmatter)

    def test_readme_and_docs_skills_cover_every_skill(self):
        frontmatter = self.frontmatter_descriptions()

        readme_skills = []
        for line in self.read_lines("README.md"):
            match = self.README_SKILLS_TABLE_ROW.match(line)
            if match:
                readme_skills.extend(re.findall(r"`([a-z0-9-]+)`", match.group(1)))
        self.assertEqual(sorted(readme_skills), sorted(frontmatter))

        docs_skills = []
        for line in self.read_lines("docs/skills.md"):
            match = self.DOCS_SKILL_ROW.match(line)
            if match:
                self.assertEqual(match.group(1), match.group(2))
                docs_skills.append(match.group(1))
        self.assertEqual(sorted(docs_skills), sorted(frontmatter))

    def test_agents_registry_states_the_actual_skill_count(self):
        skill_count = len(self.frontmatter_descriptions())
        stated = [int(match.group(1)) for match in self.STATED_COUNT.finditer(self.read_text("AGENTS.md"))]

        self.assertEqual(stated, [skill_count])


if __name__ == "__main__":
    unittest.main()

