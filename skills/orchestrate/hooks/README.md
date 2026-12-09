# Optional Host Hook Templates

`claude-settings.json` provides opt-in Claude Code hooks that reinforce the orchestrate control plane:

- **`PreToolUse`**: blocks raw `gh pr create` shell calls (requiring `ctl.py release run`, which enforces `--draft` in unattended runs) and blocks direct `Edit`/`Write` mutations to `~/.agent-workflows/*/stack.json` or `state.json` (requiring `ctl.py stack` / `ctl.py state`).
- **`PostCompact`**: runs `python3 ~/.claude/skills/orchestrate/scripts/ctl.py status` after context compaction to re-inject active stack, layer phase, lock, and budget state.

## Setup (Claude Code)

Merge the `hooks` object from `claude-settings.json` into `~/.claude/settings.json` (adjusting the `ctl.py` path if installed elsewhere).

Hosts without hook support ignore this directory and degrade gracefully via `SKILL.md`'s Boot/Restore flow.
