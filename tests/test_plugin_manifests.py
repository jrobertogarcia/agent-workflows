"""Consistency tests for the plugin manifests each host reads."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import setup

ROOT = Path(__file__).resolve().parent.parent
CLAUDE_PLUGIN = ROOT / ".claude-plugin" / "plugin.json"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
PORTABLE_PLUGIN = ROOT / "plugin.json"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class PluginManifestTests(unittest.TestCase):
    def test_identity_is_the_same_in_every_manifest(self) -> None:
        marketplace = _load(MARKETPLACE)
        self.assertEqual(marketplace["name"], "agent-workflows")
        self.assertTrue(marketplace["owner"]["name"])
        self.assertEqual(len(marketplace["plugins"]), 1)
        entry = marketplace["plugins"][0]
        self.assertEqual(entry["source"], "./")

        claude = _load(CLAUDE_PLUGIN)
        self.assertEqual(claude["name"], "agent-workflows")
        for other in (_load(PORTABLE_PLUGIN), entry):
            for key in ("name", "description", "repository"):
                self.assertEqual(other[key], claude[key])

    def test_portable_manifest_declares_the_exact_schema(self) -> None:
        self.assertEqual(
            _load(PORTABLE_PLUGIN)["$schema"], "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
        )

    def test_no_manifest_sets_a_version(self) -> None:
        # Without one, Claude Code versions the plugin by commit, so every merge reaches users.
        for path in (CLAUDE_PLUGIN, MARKETPLACE, PORTABLE_PLUGIN):
            with self.subTest(manifest=path.name):
                self.assertNotIn('"version"', path.read_text(encoding="utf-8"))

    def test_readme_lists_every_install_command(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for host, commands in setup.INSTALL_COMMANDS:
            row = next((line for line in readme.splitlines() if line.startswith(f"| {host} |")), "")
            for command in commands:
                with self.subTest(command=command):
                    self.assertIn(f"`{command}`", row)

    def test_no_root_agents_directory_is_shipped(self) -> None:
        # Claude Code and Copilot load a plugin's root agents/ by default.
        self.assertFalse((ROOT / "agents").exists())


if __name__ == "__main__":
    unittest.main()
