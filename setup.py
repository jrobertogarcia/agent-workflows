#!/usr/bin/env python3
import os
import re
import sys
import json
import shutil
import subprocess
import argparse
from pathlib import Path
from typing import Any, Dict, List, Tuple, Optional, Set

# Configuration registry class for developer tools/agents
class AgentTarget:
    def __init__(self, name: str, path: Path, file_suffix: str = "", host_dir: Optional[Path] = None):
        self.name: str = name
        self.path: Path = path
        # Directory whose existence means the host is installed.
        self.host_dir: Path = host_dir or path.parent
        self.file_suffix: str = file_suffix


class WorkflowSetupError(Exception):
    """Custom exception raised when setup/compilation operations fail."""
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
            AgentTarget("windsurf", self.home / ".windsurf" / "skills"),
        ]
        self.agent_targets: List[AgentTarget] = [
            AgentTarget("claude", self.home / ".claude" / "agents", ".md"),
            AgentTarget("gemini", self.home / ".gemini" / "config" / "agents"),
            AgentTarget("copilot", self.home / ".copilot" / "agents", ".agent.md"),
            AgentTarget("codex", self.home / ".codex" / "agents", ".toml"),
        ]


_YAML_INT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)")
_YAML_FLOAT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)\.[0-9]+")
_YAML_BLOCK_SCALARS = {"|", "|-", "|+", ">", ">-", ">+"}


def _iter_yaml_unquoted(text: str):
    """Yields (index, char, nesting_depth) for characters outside YAML single/double quotes."""
    in_single = False
    in_double = False
    escaped = False
    depth = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if in_double:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            else:
                if ch in ("]", "}") and depth > 0:
                    depth -= 1
                yield i, ch, depth
                if ch in ("[", "{"):
                    depth += 1
        i += 1


def _strip_yaml_comment(text: str) -> str:
    for i, ch, _ in _iter_yaml_unquoted(text):
        if ch == "#" and (i == 0 or text[i - 1] in (" ", "\t")):
            return text[:i].rstrip()
    return text.rstrip()


def _split_yaml_key_value(text: str) -> Optional[Tuple[str, str]]:
    for i, ch, depth in _iter_yaml_unquoted(text):
        if ch == ":" and depth == 0 and (i + 1 == len(text) or text[i + 1] in (" ", "\t")):
            return text[:i].strip(), text[i + 1:].strip()
    return None


def _split_yaml_flow(text: str) -> List[str]:
    parts: List[str] = []
    start = 0
    for i, ch, depth in _iter_yaml_unquoted(text):
        if ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def _parse_yaml_scalar(raw: str) -> Any:
    text = _strip_yaml_comment(raw).strip()
    if text == "":
        return None
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if text[0] == "[" and text[-1] == "]":
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(item) for item in _split_yaml_flow(inner) if item.strip()]
    if text[0] == "{" and text[-1] == "}":
        inner = text[1:-1].strip()
        if not inner:
            return {}
        result: Dict[str, Any] = {}
        for entry in _split_yaml_flow(inner):
            kv = _split_yaml_key_value(entry.strip())
            if kv is not None:
                key_raw, val_raw = kv
                result[str(_parse_yaml_scalar(key_raw))] = _parse_yaml_scalar(val_raw)
        return result
    if text in ("null", "Null", "NULL", "~"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if _YAML_INT_RE.fullmatch(text):
        return int(text)
    if _YAML_FLOAT_RE.fullmatch(text):
        return float(text)
    return text


def _next_yaml_line(lines: List[str], idx: int) -> int:
    while idx < len(lines):
        stripped = lines[idx].strip()
        if stripped and not stripped.startswith("#"):
            break
        idx += 1
    return idx


def _yaml_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _parse_yaml_block_scalar(lines: List[str], start: int, parent_indent: int, indicator: str) -> Tuple[str, int]:
    style = indicator[0]
    chomp = indicator[1:]
    raw_lines: List[str] = []
    i = start
    while i < len(lines):
        if lines[i].strip() == "":
            raw_lines.append("")
            i += 1
            continue
        if _yaml_indent(lines[i]) <= parent_indent:
            break
        raw_lines.append(lines[i])
        i += 1

    block_indent = min((_yaml_indent(line) for line in raw_lines if line.strip()), default=0)
    dedented = [line[block_indent:] if line.strip() else "" for line in raw_lines]

    trailing_blanks = 0
    while dedented and dedented[-1] == "":
        dedented.pop()
        trailing_blanks += 1

    if not dedented:
        return ("\n" * trailing_blanks if chomp == "+" else ""), i

    if style == "|":
        result = "\n".join(dedented)
    else:
        parts: List[str] = []
        prev_was_plain = False
        for idx, line in enumerate(dedented):
            if line == "":
                parts.append("\n")
                prev_was_plain = False
            elif line.startswith(" "):
                if idx > 0 and dedented[idx - 1] != "":
                    parts.append("\n")
                parts.append(line)
                prev_was_plain = False
            else:
                if prev_was_plain:
                    parts.append(" ")
                elif idx > 0 and dedented[idx - 1].startswith(" "):
                    parts.append("\n")
                parts.append(line)
                prev_was_plain = True
        result = "".join(parts)

    if chomp == "-":
        return result, i
    if chomp == "+":
        return result + "\n" * (1 + trailing_blanks), i
    return result + "\n", i


def _parse_yaml_block(lines: List[str], start: int, min_indent: int) -> Tuple[Any, int]:
    i = _next_yaml_line(lines, start)
    if i >= len(lines) or _yaml_indent(lines[i]) < min_indent:
        return None, i

    base_indent = _yaml_indent(lines[i])
    stripped = lines[i].lstrip(" ")
    if stripped == "-" or stripped.startswith("- "):
        items: List[Any] = []
        while i < len(lines):
            i = _next_yaml_line(lines, i)
            if i >= len(lines):
                break
            cur_indent = _yaml_indent(lines[i])
            cur_stripped = lines[i].lstrip(" ")
            if cur_indent != base_indent or not (cur_stripped == "-" or cur_stripped.startswith("- ")):
                break
            rest = cur_stripped[1:].strip()
            i += 1
            if not rest:
                value, i = _parse_yaml_block(lines, i, base_indent + 1)
                items.append(value)
            elif _strip_yaml_comment(rest).strip() in _YAML_BLOCK_SCALARS:
                indicator = _strip_yaml_comment(rest).strip()
                value, i = _parse_yaml_block_scalar(lines, i, base_indent, indicator)
                items.append(value)
            else:
                kv = _split_yaml_key_value(rest)
                if kv is not None:
                    item_indent = base_indent + 2
                    synthetic = [" " * item_indent + rest]
                    next_i = i
                    while next_i < len(lines):
                        if lines[next_i].strip() and not lines[next_i].strip().startswith("#"):
                            if _yaml_indent(lines[next_i]) < item_indent:
                                break
                        synthetic.append(lines[next_i])
                        next_i += 1
                    value, _ = _parse_yaml_block(synthetic, 0, item_indent)
                    items.append(value)
                    i = next_i
                else:
                    items.append(_parse_yaml_scalar(rest))
        return items, i

    mapping: Dict[str, Any] = {}
    while i < len(lines):
        i = _next_yaml_line(lines, i)
        if i >= len(lines):
            break
        cur_indent = _yaml_indent(lines[i])
        if cur_indent != base_indent:
            break
        cur_stripped = lines[i].lstrip(" ")
        kv = _split_yaml_key_value(cur_stripped)
        if kv is None:
            i += 1
            continue
        key_raw, val_raw = kv
        key = str(_parse_yaml_scalar(key_raw))
        val_clean = _strip_yaml_comment(val_raw).strip()
        i += 1
        if val_clean in _YAML_BLOCK_SCALARS:
            value, i = _parse_yaml_block_scalar(lines, i, base_indent, val_clean)
        elif val_clean == "":
            peek = _next_yaml_line(lines, i)
            if peek < len(lines):
                peek_indent = _yaml_indent(lines[peek])
                peek_stripped = lines[peek].lstrip(" ")
                if peek_indent > base_indent or (
                    peek_indent == base_indent and (peek_stripped == "-" or peek_stripped.startswith("- "))
                ):
                    value, i = _parse_yaml_block(lines, peek, peek_indent)
                else:
                    value = None
            else:
                value = None
        else:
            value = _parse_yaml_scalar(val_raw)
        mapping[key] = value
    return mapping, i


def parse_yaml_frontmatter(lines: List[str]) -> Dict[str, Any]:
    """Parses a subset of YAML used in skill/agent frontmatter without external dependencies."""
    parsed, _ = _parse_yaml_block(lines, 0, 0)
    return parsed if isinstance(parsed, dict) else {}


class FileSystemManager:
    """Manages files and directories (linking, copying, cleaning, parsing frontmatter)."""
    SIGNATURE_COMMENT = "<!-- Source: agent-workflows -->\n"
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
        """Returns True when target exists inside another agent-workflows checkout's skills/ or agents/."""
        if not target.exists():
            return False

        def is_checkout(root: Path) -> bool:
            return (root / "setup.py").is_file() and (root / "skills").is_dir() and (root / "agents").is_dir()

        if target.is_dir() and target.parent.name == "skills" and (target / "SKILL.md").is_file():
            return is_checkout(target.parent.parent)
        if target.is_file() and target.name == "SKILL.md" and target.parent.parent.name == "skills":
            return is_checkout(target.parent.parent.parent)
        if target.is_dir() and target.parent.name == "agents":
            return is_checkout(target.parent.parent)
        if target.is_file() and target.name == "agent.md" and target.parent.parent.name == "agents":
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

    def load_frontmatter(self, skill_md_path: Path) -> Tuple[Dict[str, Any], str]:
        """Parses a SKILL.md file and extracts its frontmatter and markdown body."""
        empty_metadata: Dict[str, Any] = {}
        if not skill_md_path.exists():
            return empty_metadata, ""

        try:
            with open(skill_md_path, "r", encoding="utf-8") as f:
                content = f.read()
        except OSError as err:
            raise WorkflowSetupError(f"Failed to read skill file {skill_md_path}: {err}")

        lines = content.splitlines()
        if len(lines) > 0 and lines[0].strip() == "---":
            end_idx = -1
            for i in range(1, len(lines)):
                if lines[i].strip() == "---":
                    end_idx = i
                    break
            if end_idx != -1:
                frontmatter_lines = lines[1:end_idx]
                body_lines = lines[end_idx + 1:]
                return parse_yaml_frontmatter(frontmatter_lines), "\n".join(body_lines)

        return empty_metadata, content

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
        is_directory: bool = False,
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
            os.symlink(source, target, target_is_directory=is_directory)
            Console.success("Linked", target.name, str(source))
            return True
        except (OSError, PermissionError):
            # Fallback to copy (Crucial for non-developer mode Windows users)
            if is_directory:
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
            else:
                try:
                    content = source.read_text(encoding="utf-8")
                    if content.startswith("---\n"):
                        # Keep the frontmatter on line 1 so hosts still parse it.
                        marked = "---\n# source: agent-workflows\n" + content[len("---\n"):]
                    else:
                        marked = self.SIGNATURE_COMMENT + content
                    target.write_text(marked, encoding="utf-8")
                    Console.success("Copied (Fallback)", target.name, "File")
                    return True
                except (OSError, UnicodeDecodeError):
                    try:
                        shutil.copy2(source, target)
                        Console.success("Copied (Fallback)", target.name, "File via binary copy")
                        return True
                    except OSError as copy_err:
                        raise WorkflowSetupError(f"Failed to copy file {source} to {target}: {copy_err}")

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


def load_skill_content(skill_folder: Path) -> Tuple[Dict[str, Any], str]:
    """Loads a skill manifest."""
    return FileSystemManager().load_frontmatter(skill_folder / "SKILL.md")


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
        skill_folder, target, repo_dir, is_directory=True, force=force, install_dir=install_dir
    )


def list_folder_names(folder: Path) -> Set[str]:
    """Returns the names of the subfolders in a repository folder."""
    try:
        return {child.name for child in folder.iterdir() if child.is_dir()}
    except OSError as err:
        raise WorkflowSetupError(f"Failed to read folder {folder}: {err}")


def toml_string(value: str, multiline: bool = False) -> str:
    """Returns a TOML basic string; multiline output parses back to exactly the input."""
    escaped: List[str] = []
    for char in value:
        if char == "\\":
            escaped.append("\\\\")
        elif char == '"':
            escaped.append('\\"')
        elif char == "\t" or (char == "\n" and multiline):
            escaped.append(char)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            escaped.append("\\n" if char == "\n" else f"\\u{ord(char):04X}")
        else:
            escaped.append(char)
    text = "".join(escaped)
    return f'"""\n{text}"""' if multiline else f'"{text}"'


def build_codex_agent_toml(name: str, metadata: Dict[str, Any], body: str) -> str:
    """Builds a Codex agent TOML file from agent frontmatter and body."""
    agent_name = str(metadata.get("name") or name)
    description = str(metadata.get("description") or "")
    lines = [
        "# source: agent-workflows",
        f"name = {toml_string(agent_name)}",
        f"description = {toml_string(description)}",
        f"developer_instructions = {toml_string(body.strip(), multiline=True)}",
    ]
    return "\n".join(lines) + "\n"


def clear_generated_target(
    target: Path,
    repo_dir: Path,
    fs_manager: FileSystemManager,
    force: bool,
    install_dir: Optional[Path] = None,
) -> bool:
    """Removes a managed (or, with force, any) existing target; returns False when an unmanaged one is kept."""
    if target.exists() or target.is_symlink():
        if not force and not fs_manager.is_managed_target(target, repo_dir, install_dir=install_dir):
            Console.warning(f"Skipped unmanaged existing target: {target}. Use --force to replace it.")
            return False
        fs_manager.clean_target(target)
    return True


def install_codex_agent(
    agent_folder: Path,
    target: Path,
    repo_dir: Path,
    fs_manager: FileSystemManager,
    force: bool = False,
    install_dir: Optional[Path] = None,
) -> bool:
    """Generates a Codex agent TOML file; it is a copy because the source marker must live in the file."""
    if not clear_generated_target(target, repo_dir, fs_manager, force, install_dir=install_dir):
        return False

    metadata, body = fs_manager.load_frontmatter(agent_folder / "agent.md")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(build_codex_agent_toml(agent_folder.name, metadata, body), encoding="utf-8")
    except OSError as err:
        raise WorkflowSetupError(f"Failed to write Codex agent {target}: {err}")
    Console.success("Generated", target.name)
    return True


def build_copilot_agent_md(content: str) -> str:
    """Returns agent.md with the source marker added and frontmatter model/tools lines removed."""
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return FileSystemManager.SIGNATURE_COMMENT + content
    # Match the input's line ending so CRLF frontmatter stays well-formed.
    newline = lines[0][len(lines[0].rstrip("\r\n")):] or "\n"
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), len(lines))
    frontmatter: List[str] = []
    skipping = False
    for line in lines[1:end]:
        if skipping:
            if line.startswith((" ", "\t", "-")):
                continue
            skipping = False
        if line.startswith(("model:", "tools:")):
            skipping = True
            continue
        frontmatter.append(line)
    return "".join([lines[0], "# source: agent-workflows" + newline, *frontmatter, *lines[end:]])


def install_copilot_agent(
    agent_folder: Path,
    target: Path,
    repo_dir: Path,
    fs_manager: FileSystemManager,
    force: bool = False,
    install_dir: Optional[Path] = None,
) -> bool:
    """Generates a Copilot agent file without model/tools lines, so Copilot uses its own defaults."""
    if not clear_generated_target(target, repo_dir, fs_manager, force, install_dir=install_dir):
        return False

    try:
        content = (agent_folder / "agent.md").read_text(encoding="utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(build_copilot_agent_md(content), encoding="utf-8")
    except OSError as err:
        raise WorkflowSetupError(f"Failed to write Copilot agent {target}: {err}")
    Console.success("Generated", target.name)
    return True


GEMINI_AGENT_TOOLS = (
    "read_file",
    "edit_file",
    "write_file",
    "run_command",
    "manage_task",
    "search_web",
)
GEMINI_READONLY_AGENT_TOOLS = ("read_file",)
WRITE_AGENT_TOOLS = frozenset({
    "write",
    "edit",
    "multiedit",
    "bash",
    "notebookedit",
    "write_file",
    "edit_file",
    "run_command",
})
GEMINI_VALID_MODELS = {"inherit", "flash_lite", "flash", "pro"}


def _is_readonly_agent(metadata: Dict[str, Any]) -> bool:
    """Returns True when frontmatter declares a tools allowlist containing no write/exec tools."""
    raw_tools = metadata.get("tools")
    if raw_tools is None:
        return False
    if isinstance(raw_tools, (list, tuple)):
        tools = [str(tool).strip().lower() for tool in raw_tools]
    elif isinstance(raw_tools, str):
        tools = [tool.strip().lower() for tool in raw_tools.split(",") if tool.strip()]
    else:
        return False
    return all(tool not in WRITE_AGENT_TOOLS for tool in tools)


def yaml_string(value: str) -> str:
    """Returns a double-quoted single-line YAML string."""
    escaped: List[str] = []
    for char in value:
        if char == "\\":
            escaped.append("\\\\")
        elif char == '"':
            escaped.append('\\"')
        elif char == "\n":
            escaped.append("\\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            escaped.append(f"\\u{ord(char):04X}")
        else:
            escaped.append(char)
    return f'"{"".join(escaped)}"'


def build_gemini_agent_md(name: str, metadata: Dict[str, Any], body: str) -> str:
    """Builds an Antigravity agent.md with explicit tool permissions and a native model, if any."""
    agent_name = str(metadata.get("name") or name)
    description = yaml_string(str(metadata.get("description") or ""))
    lines = [
        "---",
        f"name: {agent_name}",
        f"description: {description}",
    ]
    model = str(metadata.get("model") or "").strip()
    if model in GEMINI_VALID_MODELS:
        lines.append(f"model: {model}")
    tools = GEMINI_READONLY_AGENT_TOOLS if _is_readonly_agent(metadata) else GEMINI_AGENT_TOOLS
    lines.extend([
        "subagent: true",
        "mainAgent: false",
        f"tools: [{', '.join(tools)}]",
        "---",
    ])
    frontmatter = "\n".join(lines)
    stripped_body = body.strip()
    if stripped_body:
        return f"{frontmatter}\n\n{stripped_body}\n"
    return f"{frontmatter}\n"


def install_gemini_agent(
    agent_folder: Path,
    target: Path,
    repo_dir: Path,
    fs_manager: FileSystemManager,
    force: bool = False,
    install_dir: Optional[Path] = None,
) -> bool:
    """Generates an Antigravity agent directory with explicit tool permissions and source marker."""
    if not clear_generated_target(target, repo_dir, fs_manager, force, install_dir=install_dir):
        return False

    metadata, body = fs_manager.load_frontmatter(agent_folder / "agent.md")
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / fs_manager.MARKER_FILE).touch()
        (target / "agent.md").write_text(
            build_gemini_agent_md(agent_folder.name, metadata, body), encoding="utf-8"
        )
    except OSError as err:
        raise WorkflowSetupError(f"Failed to write Antigravity agent {target}: {err}")
    Console.success("Generated", target.name)
    return True


def install_agent(
    agent_folder: Path,
    target: AgentTarget,
    repo_dir: Path,
    fs_manager: FileSystemManager,
    force: bool = False,
    install_dir: Optional[Path] = None,
) -> bool:
    """Installs an agent in the form the target host reads."""
    agent_md = agent_folder / "agent.md"
    if not agent_md.exists():
        return False

    name = agent_folder.name
    if target.file_suffix == ".toml":
        return install_codex_agent(
            agent_folder, target.path / f"{name}.toml", repo_dir, fs_manager, force=force, install_dir=install_dir
        )
    if target.name == "copilot":
        return install_copilot_agent(
            agent_folder,
            target.path / f"{name}{target.file_suffix}",
            repo_dir,
            fs_manager,
            force=force,
            install_dir=install_dir,
        )
    if target.name == "gemini":
        return install_gemini_agent(
            agent_folder, target.path / name, repo_dir, fs_manager, force=force, install_dir=install_dir
        )
    if not target.file_suffix:
        return fs_manager.link_or_copy(
            agent_folder,
            target.path / name,
            repo_dir,
            is_directory=True,
            force=force,
            install_dir=install_dir,
        )
    return fs_manager.link_or_copy(
        agent_md,
        target.path / f"{name}{target.file_suffix}",
        repo_dir,
        force=force,
        install_dir=install_dir,
    )


def sync_target_directory(
    target_path: Path,
    active_names: Set[str],
    repo_dir: Path,
    fs_manager: FileSystemManager,
    file_suffix: str = "",
    uninstall_all: bool = False,
    install_dir: Optional[Path] = None,
) -> None:
    """Removes orphaned or stale rules in the target directory managed by this repository."""
    if not target_path.exists():
        return

    try:
        items = list(target_path.iterdir())
    except OSError as err:
        Console.warning(f"Failed to read target directory {target_path} for sync/cleanup: {err}")
        return

    for item in items:
        if fs_manager.is_managed_target(item, repo_dir, install_dir=install_dir):
            # Extract skill name from target file/folder name
            skill_name = item.name
            if file_suffix and skill_name.endswith(file_suffix):
                skill_name = skill_name[:-len(file_suffix)]

            # Remove if uninstalling or skill no longer active
            if uninstall_all or skill_name not in active_names:
                try:
                    fs_manager.clean_target(item)
                    Console.success("Cleaned Orphaned", item.name)
                except WorkflowSetupError as err:
                    Console.error(f"Failed to clean orphaned target {item.name}: {err}")


def install_global(skills_dir: Path, config: AppConfig, fs_manager: FileSystemManager, force: bool = False) -> int:
    """Installs skills and agents globally for detected agent tool folders; returns how many were skipped."""
    skipped = 0
    Console.info("Scanning active agent configurations...")
    linked_any = False
    repo_dir = skills_dir.parent.resolve()
    skill_names = list_folder_names(skills_dir)
    agents_dir = repo_dir / "agents"
    agent_names = list_folder_names(agents_dir) if agents_dir.exists() else set()

    for target in config.targets:
        # Check if the parent configuration folder exists (indicates tool is active/installed)
        if target.host_dir.exists():
            Console.info(f"\nConfiguring {target.name.upper()} skills at: {target.path}")
            try:
                target.path.mkdir(parents=True, exist_ok=True)
            except OSError as err:
                raise WorkflowSetupError(f"Failed to create target directory {target.path}: {err}")

            # Sync target path to clean up any orphaned rules first!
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

    for agent_target in config.agent_targets:
        if agent_target.path.parent.exists():
            Console.info(f"\nConfiguring {agent_target.name.upper()} agents at: {agent_target.path}")
            sync_target_directory(
                agent_target.path,
                agent_names,
                repo_dir,
                fs_manager,
                file_suffix=agent_target.file_suffix,
                install_dir=config.install_dir,
            )
            for name in sorted(agent_names):
                if not install_agent(
                    agents_dir / name,
                    agent_target,
                    repo_dir,
                    fs_manager,
                    force=force,
                    install_dir=config.install_dir,
                ):
                    skipped += 1

    if not linked_any:
        Console.info("\nNo active agent config directories (e.g. ~/.claude/skills or ~/.gemini/config/skills) were detected.")
        Console.info("Please run your agent tools at least once to initialize their default paths.")
    return skipped


def run_git(*args: str) -> str:
    """Runs a git command and returns its stdout, raising WorkflowSetupError when it fails."""
    try:
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError) as err:
        detail = getattr(err, "stderr", "") or err
        raise WorkflowSetupError(f"git {' '.join(args)} failed: {str(detail).strip()}")


def _warn_skipped_entries(skipped: int) -> None:
    if skipped:
        Console.warning(
            f"{skipped} entries were skipped as unmanaged. Run `unlink` from your old checkout, or pass --force."
        )


def install_ref(origin: str, ref: Optional[str], config: AppConfig, fs_manager: FileSystemManager, force: bool = False) -> None:
    """Checks out a release tag (the newest when ref is None) detached in the install directory and links its skills."""
    install_dir = config.install_dir
    if (install_dir / ".git").exists():
        run_git("-C", str(install_dir), "fetch", "--force", "--tags", origin)
    else:
        install_dir.parent.mkdir(parents=True, exist_ok=True)
        run_git("clone", origin, str(install_dir))
    if ref is None:
        tags = run_git("-C", str(install_dir), "tag", "--list", "v*", "--sort=-version:refname").split()
        if not tags:
            raise WorkflowSetupError(f"No release tags found in {origin}.")
        ref = tags[0]
    run_git("-C", str(install_dir), "checkout", "--detach", f"refs/tags/{ref}")
    Console.info(f"Installed {ref} at {install_dir}")

    checked_out_setup = install_dir / "setup.py"
    if checked_out_setup.exists():
        cmd = [sys.executable, str(checked_out_setup), "link", *(["--force"] if force else [])]
        env = {**os.environ, "HOME": str(config.home), "USERPROFILE": str(config.home)}
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, env=env)
        except OSError as err:
            raise WorkflowSetupError(f"Failed to run checked-out installer {checked_out_setup}: {err}")
        if result.stdout:
            sys.stdout.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise WorkflowSetupError(
                f"Checked-out installer failed (exit {result.returncode}): {detail}"
            )
        return

    _warn_skipped_entries(install_global(install_dir / "skills", config, fs_manager, force=force))


def uninstall_global(skills_dir: Path, config: AppConfig, fs_manager: FileSystemManager) -> None:
    """Cleans up all globally linked/copied skills and agents."""
    Console.info("Cleaning global agent configurations...")
    repo_dir = skills_dir.parent.resolve()
    for target in config.targets:
        if target.path.exists():
            Console.info(f"\nCleaning {target.name.upper()} skills at: {target.path}")
            sync_target_directory(
                target.path, set(), repo_dir, fs_manager, uninstall_all=True, install_dir=config.install_dir
            )
    for agent_target in config.agent_targets:
        if agent_target.path.exists():
            Console.info(f"\nCleaning {agent_target.name.upper()} agents at: {agent_target.path}")
            sync_target_directory(
                agent_target.path,
                set(),
                repo_dir,
                fs_manager,
                file_suffix=agent_target.file_suffix,
                uninstall_all=True,
                install_dir=config.install_dir,
            )


# Not compiled into project rules: these skills need subagents, which Cursor and Windsurf rules lack.
PROJECT_EXCLUDED_SKILLS = {"orchestrate", "review-pr"}
_SIBLING_DOC_RE = re.compile(r"`(\.\./[a-z0-9-]+/[A-Za-z0-9._-]+\.md)`")


def collect_skill_extra_docs(skill_folder: Path, skills_dir: Path, body: str) -> List[Path]:
    """Returns local extra docs and backticked sibling skill docs (deduplicated, bounded to skills_dir)."""
    resolved_skills_dir = skills_dir.resolve(strict=False)
    docs: List[Path] = []
    seen: Set[Path] = set()

    for extra in sorted(p for p in skill_folder.glob("*.md") if p.name != "SKILL.md"):
        resolved = extra.resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            docs.append(resolved)

    for match in _SIBLING_DOC_RE.finditer(body):
        rel = match.group(1)
        resolved = (skill_folder / rel).resolve(strict=False)
        if resolved_skills_dir not in resolved.parents:
            raise WorkflowSetupError(
                f"Skill {skill_folder.name} references sibling doc outside skills directory: {rel}"
            )
        if not resolved.is_file():
            raise WorkflowSetupError(
                f"Skill {skill_folder.name} references missing sibling doc: {rel}"
            )
        if resolved not in seen:
            seen.add(resolved)
            docs.append(resolved)

    return docs


class RuleCompiler:
    """Base class defining the interface for rule compilers."""
    def destination_path(self, skill_name: str, project_path: Path) -> Path:
        raise NotImplementedError

    def compile(self, skill_name: str, metadata: Dict[str, Any], body: str, project_path: Path) -> None:
        raise NotImplementedError

    def clean(self, project_path: Path, fs_manager: FileSystemManager, active_skills: Set[str], repo_dir: Path, uninstall_all: bool = False) -> None:
        raise NotImplementedError


class CursorRuleCompiler(RuleCompiler):
    """Compiles rules into Cursor's .mdc format."""
    def destination_path(self, skill_name: str, project_path: Path) -> Path:
        return project_path / ".cursor" / "rules" / f"{skill_name}.mdc"

    def compile(self, skill_name: str, metadata: Dict[str, Any], body: str, project_path: Path) -> None:
        try:
            cursor_dir = project_path / ".cursor" / "rules"
            cursor_dir.mkdir(parents=True, exist_ok=True)
            cursor_file = self.destination_path(skill_name, project_path)
            desc = str(metadata.get("description") or f"Behavior rule for {skill_name}")
            cursor_content = (
                f"---\n"
                f"description: {yaml_string(desc)}\n"
                f"alwaysApply: false\n"
                f"source: agent-workflows\n"
                f"---\n\n"
                f"{body.strip()}\n"
            )
            with open(cursor_file, "w", encoding="utf-8") as f:
                f.write(cursor_content)
            Console.success("Cursor Rule Created", str(cursor_file.relative_to(project_path)))
        except OSError as err:
            raise WorkflowSetupError(f"Failed to write Cursor rule for {skill_name}: {err}")

    def clean(self, project_path: Path, fs_manager: FileSystemManager, active_skills: Set[str], repo_dir: Path, uninstall_all: bool = False) -> None:
        cursor_dir = project_path / ".cursor" / "rules"
        if not cursor_dir.exists():
            return
        try:
            for item in cursor_dir.iterdir():
                if fs_manager.is_managed_target(item, repo_dir):
                    skill_name = item.name[:-4]  # strip '.mdc'
                    if uninstall_all or skill_name not in active_skills:
                        fs_manager.clean_target(item)
                        Console.success("Cursor Rule Cleaned", str(item.relative_to(project_path)))
        except OSError as err:
            raise WorkflowSetupError(f"Failed to list Cursor rules directory for clean: {err}")


class WindsurfRuleCompiler(RuleCompiler):
    """Compiles rules into Windsurf's .md rule format."""
    def destination_path(self, skill_name: str, project_path: Path) -> Path:
        return project_path / ".windsurf" / "rules" / f"{skill_name}.md"

    def compile(self, skill_name: str, metadata: Dict[str, Any], body: str, project_path: Path) -> None:
        try:
            windsurf_dir = project_path / ".windsurf" / "rules"
            windsurf_dir.mkdir(parents=True, exist_ok=True)
            windsurf_file = self.destination_path(skill_name, project_path)
            desc = str(metadata.get("description") or f"Behavior rule for {skill_name}")
            title = skill_name.replace('-', ' ').title()
            windsurf_content = (
                f"---\n"
                f"trigger: model_decision\n"
                f"description: {yaml_string(desc)}\n"
                f"source: agent-workflows\n"
                f"---\n\n"
                f"# {title}\n\n"
                f"{body.strip()}\n"
            )
            with open(windsurf_file, "w", encoding="utf-8") as f:
                f.write(windsurf_content)
            Console.success("Windsurf Rule Created", str(windsurf_file.relative_to(project_path)))
        except OSError as err:
            raise WorkflowSetupError(f"Failed to write Windsurf rule for {skill_name}: {err}")

    def clean(self, project_path: Path, fs_manager: FileSystemManager, active_skills: Set[str], repo_dir: Path, uninstall_all: bool = False) -> None:
        windsurf_dir = project_path / ".windsurf" / "rules"
        if not windsurf_dir.exists():
            return
        try:
            for item in windsurf_dir.iterdir():
                if fs_manager.is_managed_target(item, repo_dir):
                    skill_name = item.name[:-3]  # strip '.md'
                    if uninstall_all or skill_name not in active_skills:
                        fs_manager.clean_target(item)
                        Console.success("Windsurf Rule Cleaned", str(item.relative_to(project_path)))
        except OSError as err:
            raise WorkflowSetupError(f"Failed to list Windsurf rules directory for clean: {err}")


def preflight_project_compilation(
    skills_to_compile: List[Tuple[str, Dict[str, Any], str]],
    compilers: List[RuleCompiler],
    project_path: Path,
    fs_manager: FileSystemManager,
    repo_dir: Path,
    force: bool = False,
) -> None:
    """Aborts before any writes when unmanaged destination collisions exist."""
    collisions: List[Path] = []
    for skill_name, _, _ in skills_to_compile:
        for compiler in compilers:
            destination = compiler.destination_path(skill_name, project_path)
            if (destination.exists() or destination.is_symlink()) and not fs_manager.is_managed_target(destination, repo_dir):
                collisions.append(destination)

    if collisions and not force:
        collision_list = ", ".join(str(path) for path in collisions)
        raise WorkflowSetupError(
            f"Refusing to overwrite unmanaged project rules: {collision_list}. Use --force to replace them."
        )


def compile_project(
    skills_dir: Path,
    project_path: Path,
    fs_manager: FileSystemManager,
    clean_only: bool = False,
    force: bool = False,
) -> None:
    """Compiles rules locally into the target project workspace for all registered compilers."""
    project_path = project_path.resolve()
    if not project_path.is_dir():
        raise WorkflowSetupError(f"Target path {project_path} is not a valid directory.")

    compilers: List[RuleCompiler] = [
        CursorRuleCompiler(),
        WindsurfRuleCompiler()
    ]

    active_skills = list_folder_names(skills_dir) - PROJECT_EXCLUDED_SKILLS
    repo_dir = skills_dir.parent.resolve()

    Console.info(f"Configuring project-level rules at: {project_path}")

    skills_to_compile: List[Tuple[str, Dict[str, Any], str]] = []
    try:
        for skill_folder in skills_dir.iterdir():
            if skill_folder.is_dir() and skill_folder.name in active_skills:
                skill_md = skill_folder / "SKILL.md"
                if not skill_md.exists():
                    continue
                metadata, body = load_skill_content(skill_folder)
                # Rules are single files, so inline the skill's reference docs.
                for extra in collect_skill_extra_docs(skill_folder, skills_dir, body):
                    body += "\n\n" + extra.read_text(encoding="utf-8")
                skills_to_compile.append((skill_folder.name, metadata, body))
    except OSError as err:
        raise WorkflowSetupError(f"Failed to list skills during compilation: {err}")

    if not clean_only:
        preflight_project_compilation(skills_to_compile, compilers, project_path, fs_manager, repo_dir, force=force)

    # Synchronize/clean managed rules only after preflight passes
    for compiler in compilers:
        compiler.clean(project_path, fs_manager, active_skills, repo_dir, uninstall_all=clean_only)

    if clean_only:
        return

    for skill_name, metadata, body in skills_to_compile:
        for compiler in compilers:
            destination = compiler.destination_path(skill_name, project_path)
            if (destination.exists() or destination.is_symlink()) and not fs_manager.is_managed_target(destination, repo_dir):
                fs_manager.clean_target(destination)
            compiler.compile(skill_name, metadata, body, project_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Shared Agent Skills Repository installer script.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Link command
    link_parser = subparsers.add_parser("link", help="Link skills globally to active agent config directories.")
    link_parser.add_argument("--force", action="store_true", help="Replace existing unmanaged target files or directories.")

    # Install command
    install_parser = subparsers.add_parser("install", help="Check out a release tag and link its skills globally.")
    install_parser.add_argument("--ref", help="Release tag to install (defaults to the newest).")
    install_parser.add_argument("--force", action="store_true", help="Replace existing unmanaged target files or directories.")

    # Unlink command
    subparsers.add_parser("unlink", help="Unlink global skills from agent config directories.")

    # Project command
    proj_parser = subparsers.add_parser("project", help="Link/Compile skills locally for Cursor and Windsurf in a project.")
    proj_parser.add_argument("--path", default=".", help="Path to the local project workspace root (defaults to current directory).")
    proj_parser.add_argument("--clean", action="store_true", help="Remove all compiled rules in the project workspace.")
    proj_parser.add_argument("--force", action="store_true", help="Replace existing unmanaged project rule files.")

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
            _warn_skipped_entries(install_global(skills_dir, config, fs_manager, force=args.force))
        elif args.command == "install":
            origin = subprocess.run(
                ["git", "-C", str(repo_dir), "remote", "get-url", "origin"], capture_output=True, text=True
            ).stdout.strip()
            if not origin:
                raise WorkflowSetupError("No origin remote found in this checkout.")
            install_ref(origin, args.ref, config, fs_manager, force=args.force)
        elif args.command == "unlink":
            uninstall_global(skills_dir, config, fs_manager)
        elif args.command == "project":
            compile_project(skills_dir, Path(args.path), fs_manager, clean_only=args.clean, force=args.force)
    except WorkflowSetupError as err:
        Console.error(str(err))
        sys.exit(1)


if __name__ == "__main__":
    main()
