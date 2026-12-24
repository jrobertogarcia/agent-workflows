#!/usr/bin/env python3
import json
import os
import sys
import shlex
import shutil
import argparse
from pathlib import Path
from typing import List, Optional, Set

# Configuration registry class for developer tools/agents
class AgentTarget:
    def __init__(self, name: str, path: Path, host_dir: Optional[Path] = None):
        self.name: str = name
        self.path: Path = path
        # Directory whose existence means the host is installed.
        self.host_dir: Path = host_dir or path.parent


class WorkflowSetupError(Exception):
    """Custom exception raised when setup operations fail."""
    pass


class Console:
    """Helper for formatted console logging output."""
    @staticmethod
    def info(message: str) -> None:
        print(message)

    @staticmethod
    def success(action: str, target: str, detail: str = "") -> None:
        extra = f" -> {detail}" if detail else ""
        print(f"  [{action}] {target}{extra}")

    @staticmethod
    def warning(message: str) -> None:
        print(f"  [Warning] {message}")

    @staticmethod
    def error(message: str) -> None:
        print(f"  [Error] {message}", file=sys.stderr)


class AppConfig:
    """Encapsulates system configuration and active agent targets."""
    def __init__(self, home_dir: Optional[Path] = None):
        self.home: Path = home_dir or Path.home()
        self.install_dir: Path = self.home / ".local" / "share" / "agent-workflows"
        self.targets: List[AgentTarget] = [
            AgentTarget("claude", self.home / ".claude" / "skills"),
            AgentTarget("gemini", self.home / ".gemini" / "config" / "skills"),
            AgentTarget("copilot", self.home / ".copilot" / "skills"),
            AgentTarget("codex", self.home / ".agents" / "skills", host_dir=self.home / ".codex"),
            AgentTarget("cursor", self.home / ".cursor" / "skills"),
        ]
        # Only older versions installed here; `link` and `unlink` both remove what they left.
        self.cleanup_paths: List[Path] = [
            self.home / ".claude" / "agents",
            self.home / ".gemini" / "config" / "agents",
            self.home / ".copilot" / "agents",
            self.home / ".codex" / "agents",
            self.home / ".windsurf" / "skills",
        ]


README_URL = "https://github.com/jrobertogarcia/agent-workflows#installation"
INSTALL_COMMANDS = (
    ("Claude Code", (
        "claude plugin marketplace add jrobertogarcia/agent-workflows",
        "claude plugin install agent-workflows@agent-workflows",
    )),
    ("Codex (untested)", (
        "codex plugin marketplace add jrobertogarcia/agent-workflows",
        "codex plugin add agent-workflows@agent-workflows",
    )),
    ("Copilot (untested)", (
        "copilot plugin marketplace add jrobertogarcia/agent-workflows",
        "copilot plugin install agent-workflows@agent-workflows",
    )),
    ("Antigravity (untested)", (
        "agy plugin install https://github.com/jrobertogarcia/agent-workflows",
    )),
    ("Cursor, Devin, others", (
        "npx skills add jrobertogarcia/agent-workflows --skill '*' -g -a cursor devin",
    )),
)


def print_install_notice(setup_path: Path) -> None:
    """Prints how to move from copies installed by this script to each host's own plugin commands."""
    Console.info("\nInstall and update these skills with your coding agent's own commands, not `setup.py install`.")
    Console.info("\n1. Remove the old copies first, or every skill appears twice:")
    Console.info(f"     python3 {shlex.quote(str(setup_path))} unlink")
    Console.info("\n2. Install for each host you use:")
    for host, commands in INSTALL_COMMANDS:
        Console.info(f"   {host}")
        for command in commands:
            Console.info(f"     {command}")
    Console.info(f"\nUpdate commands and details: {README_URL}")


class FileSystemManager:
    """Manages files and directories (linking, copying, cleaning)."""
    MARKER_FILE = ".agent-workflows-source"
    MAX_HEADER_SCAN_BYTES = 65536

    def _is_path_in_repo(self, path: Path, repo_dir: Path) -> bool:
        """Checks whether a path is equal to or nested inside the repository directory."""
        try:
            resolved_path = path.resolve(strict=False)
            resolved_repo = repo_dir.resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            return False

        return resolved_path == resolved_repo or resolved_repo in resolved_path.parents

    def _is_other_checkout_target(self, target: Path) -> bool:
        """Returns True when target is a skill or agent of another agent-workflows checkout."""
        def has_own_manifest(root: Path) -> bool:
            try:
                manifest = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            return isinstance(manifest, dict) and manifest.get("name") == "agent-workflows"

        def is_checkout(root: Path) -> bool:
            return (
                (root / "setup.py").is_file()
                and (root / "skills").is_dir()
                and ((root / "agents").is_dir() or has_own_manifest(root))
            )

        if target.is_dir() and target.parent.name == "skills" and (target / "SKILL.md").is_file():
            return is_checkout(target.parent.parent)
        if target.is_file() and target.name == "SKILL.md" and target.parent.parent.name == "skills":
            return is_checkout(target.parent.parent.parent)
        # Newer checkouts have no agents/, so links into it may dangle.
        if (target.is_dir() or not target.exists()) and target.parent.name == "agents":
            return is_checkout(target.parent.parent)
        if (target.is_file() or not target.exists()) and target.name == "agent.md" and target.parent.parent.name == "agents":
            return is_checkout(target.parent.parent.parent)
        return False

    def _has_managed_header_marker(self, content: str) -> bool:
        """Checks leading comments or the opening YAML frontmatter block for a managed source marker."""
        lines = content.splitlines()
        if not lines:
            return False

        def is_marker_line(stripped: str) -> bool:
            return (
                stripped == "# source: agent-workflows"
                or stripped == "source: agent-workflows"
                or stripped.startswith("<!-- Source: agent-workflows -->")
            )

        if lines[0].strip() == "---":
            for i in range(1, len(lines)):
                if lines[i].strip() == "---":
                    return any(is_marker_line(line.strip()) for line in lines[1:i])
            return False

        saw_non_empty = False
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if not saw_non_empty:
                saw_non_empty = True
                if stripped == "# source: agent-workflows":
                    return True
            if stripped.startswith("<!--"):
                if is_marker_line(stripped):
                    return True
                continue
            break
        return False

    def clean_target(self, target: Path) -> None:
        """Safely deletes a file, directory, or symlink at the target path."""
        try:
            if target.is_symlink() or target.is_file():
                target.unlink()
            elif target.is_dir():
                shutil.rmtree(target)
        except OSError as err:
            raise WorkflowSetupError(f"Failed to clean target {target}: {err}")

    def link_or_copy(
        self,
        source: Path,
        target: Path,
        repo_dir: Path,
        force: bool = False,
        install_dir: Optional[Path] = None,
    ) -> bool:
        """Attempts to create a symlink; falls back to copying on OS permission restrictions."""
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            raise WorkflowSetupError(f"Failed to create directory {target.parent}: {err}")

        if target.exists() or target.is_symlink():
            if not force and not self.is_managed_target(target, repo_dir, install_dir=install_dir):
                Console.warning(f"Skipped unmanaged existing target: {target}. Use --force to replace it.")
                return False
            self.clean_target(target)

        try:
            os.symlink(source, target, target_is_directory=True)
            Console.success("Linked", target.name, str(source))
            return True
        except (OSError, PermissionError):
            # Fallback to copy (Crucial for non-developer mode Windows users)
            try:
                shutil.copytree(source, target)
                try:
                    (target / self.MARKER_FILE).touch()
                except OSError as err:
                    Console.warning(f"Failed to write source signature to {target}: {err}")
                Console.success("Copied (Fallback)", target.name, "Directory")
                return True
            except OSError as err:
                raise WorkflowSetupError(f"Failed to copy directory {source} to {target}: {err}")

    def is_managed_target(self, item: Path, repo_dir: Path, install_dir: Optional[Path] = None) -> bool:
        """Determines whether a target item (symlink, file, or directory) is managed by this repository."""
        effective_install_dir = install_dir if install_dir is not None else AppConfig().install_dir
        managed_roots = (
            repo_dir,
            effective_install_dir / "skills",
            effective_install_dir / "agents",
        )

        # 1. Symlink check
        if item.is_symlink():
            candidates: List[Path] = []
            try:
                candidates.append(item.resolve(strict=False))
            except (OSError, RuntimeError, ValueError):
                pass
            try:
                raw_target = Path(os.readlink(item))
                if not raw_target.is_absolute():
                    raw_target = item.parent / raw_target
                candidates.append(raw_target)
            except (OSError, RuntimeError, ValueError):
                pass

            for candidate in candidates:
                if any(self._is_path_in_repo(candidate, root) for root in managed_roots):
                    return True
            if candidates and self._is_other_checkout_target(candidates[0]):
                return True
        # 2. Directory Copy check (contains marker file)
        elif item.is_dir():
            if (item / self.MARKER_FILE).exists():
                return True
        # 3. File Copy check (leading comments or opening YAML frontmatter)
        elif item.is_file():
            try:
                with open(item, "r", encoding="utf-8", errors="ignore") as f:
                    content_sample = f.read(self.MAX_HEADER_SCAN_BYTES)
                if self._has_managed_header_marker(content_sample):
                    return True
            except OSError:
                pass

        return False


def install_skill(
    skill_folder: Path,
    target: Path,
    repo_dir: Path,
    fs_manager: FileSystemManager,
    force: bool = False,
    install_dir: Optional[Path] = None,
) -> bool:
    """Installs a skill globally."""
    if not (skill_folder / "SKILL.md").exists():
        return False
    return fs_manager.link_or_copy(
        skill_folder, target, repo_dir, force=force, install_dir=install_dir
    )


def list_folder_names(folder: Path) -> Set[str]:
    """Returns the names of the subfolders in a repository folder."""
    try:
        return {child.name for child in folder.iterdir() if child.is_dir()}
    except OSError as err:
        raise WorkflowSetupError(f"Failed to read folder {folder}: {err}")


def sync_target_directory(
    target_path: Path,
    active_names: Set[str],
    repo_dir: Path,
    fs_manager: FileSystemManager,
    install_dir: Optional[Path] = None,
) -> None:
    """Removes orphaned or stale entries in the target directory managed by this repository."""
    if not target_path.exists():
        return

    try:
        items = list(target_path.iterdir())
    except OSError as err:
        Console.warning(f"Failed to read target directory {target_path} for sync/cleanup: {err}")
        return

    for item in items:
        if item.name not in active_names and fs_manager.is_managed_target(item, repo_dir, install_dir=install_dir):
            try:
                fs_manager.clean_target(item)
                Console.success("Cleaned Orphaned", item.name)
            except WorkflowSetupError as err:
                Console.error(f"Failed to clean orphaned target {item.name}: {err}")


def clean_old_locations(repo_dir: Path, config: AppConfig, fs_manager: FileSystemManager) -> None:
    """Removes the agents and Windsurf skills that older versions installed."""
    for path in config.cleanup_paths:
        sync_target_directory(path, set(), repo_dir, fs_manager, install_dir=config.install_dir)


def install_global(skills_dir: Path, config: AppConfig, fs_manager: FileSystemManager, force: bool = False) -> int:
    """Installs skills globally for detected agent tool folders; returns how many were skipped."""
    skipped = 0
    Console.info("Scanning active agent configurations...")
    linked_any = False
    repo_dir = skills_dir.parent.resolve()
    skill_names = list_folder_names(skills_dir)

    for target in config.targets:
        # Check if the parent configuration folder exists (indicates tool is active/installed)
        if target.host_dir.exists():
            Console.info(f"\nConfiguring {target.name.upper()} skills at: {target.path}")
            try:
                target.path.mkdir(parents=True, exist_ok=True)
            except OSError as err:
                raise WorkflowSetupError(f"Failed to create target directory {target.path}: {err}")

            # Sync target path to clean up any orphaned skills first!
            sync_target_directory(
                target.path, skill_names, repo_dir, fs_manager, install_dir=config.install_dir
            )

            for name in sorted(skill_names):
                if not install_skill(
                    skills_dir / name,
                    target.path / name,
                    repo_dir,
                    fs_manager,
                    force=force,
                    install_dir=config.install_dir,
                ):
                    skipped += 1
            linked_any = True

    clean_old_locations(repo_dir, config, fs_manager)

    if not linked_any:
        Console.info("\nNo active agent config directories (e.g. ~/.claude/skills or ~/.gemini/config/skills) were detected.")
        Console.info("Please run your agent tools at least once to initialize their default paths.")
    return skipped


def uninstall_global(skills_dir: Path, config: AppConfig, fs_manager: FileSystemManager) -> None:
    """Cleans up all globally linked/copied skills, and what older versions installed."""
    Console.info("Cleaning global agent configurations...")
    repo_dir = skills_dir.parent.resolve()
    for target in config.targets:
        if target.path.exists():
            Console.info(f"\nCleaning {target.name.upper()} skills at: {target.path}")
            sync_target_directory(
                target.path, set(), repo_dir, fs_manager, install_dir=config.install_dir
            )
    clean_old_locations(repo_dir, config, fs_manager)


def main() -> None:
    parser = argparse.ArgumentParser(description="Shared Agent Skills Repository installer script.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Link command
    link_parser = subparsers.add_parser("link", help="Link skills globally to active agent config directories.")
    link_parser.add_argument("--force", action="store_true", help="Replace existing unmanaged target files or directories.")

    # Install command
    install_parser = subparsers.add_parser("install", help="Print each host's own install commands; installs nothing.")
    install_parser.add_argument("--ref", help="Ignored.")
    install_parser.add_argument("--force", action="store_true", help="Ignored.")

    # Unlink command
    subparsers.add_parser("unlink", help="Unlink global skills from agent config directories.")

    args = parser.parse_args()

    repo_dir = Path(__file__).parent.resolve()
    skills_dir = repo_dir / "skills"

    if not skills_dir.exists() or not skills_dir.is_dir():
        Console.error(f"skills directory not found at {skills_dir}")
        sys.exit(1)

    config = AppConfig()
    fs_manager = FileSystemManager()

    try:
        if args.command == "link":
            skipped = install_global(skills_dir, config, fs_manager, force=args.force)
            if skipped:
                Console.warning(
                    f"{skipped} entries were skipped as unmanaged. Run `unlink` from your old checkout, or pass --force."
                )
            if repo_dir == config.install_dir.resolve():
                # The previous `setup.py install` updates by running the new release's `link` from here.
                print_install_notice(repo_dir / "setup.py")
        elif args.command == "install":
            if args.ref or args.force:
                Console.warning("--ref and --force are ignored.")
            print_install_notice(repo_dir / "setup.py")
        elif args.command == "unlink":
            uninstall_global(skills_dir, config, fs_manager)
    except WorkflowSetupError as err:
        Console.error(str(err))
        sys.exit(1)


if __name__ == "__main__":
    main()
