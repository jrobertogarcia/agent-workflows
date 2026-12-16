# Agentic Engineering Workflows

Skills for delivering software with coding agents through explicit, human-gated phases: context gathering, planning, implementation, verification, fresh-thread review, and release. Use the skills one by one, or let `orchestrate` drive a requirement end to end, on one branch or a stack of branches.

*   [LIFECYCLE.md](LIFECYCLE.md): the phases, thread boundaries, orchestrated mode, and stack maintenance.
*   [AGENTS.md](AGENTS.md): the routing index for coding agents.

---

## Skills Index

### Analyze
*   **`gather-context`**: Gather and organize context for a given file, folder, or component before planning or coding. Use when starting work on unfamiliar code.
*   **`research-web`**: Research current best practices and trade-offs from authoritative sources. Use when a decision needs external evidence.
*   **`review-story`**: Audit a user story for gaps, conflicts, and missing detail. Use before planning or implementing a requirement.
*   **`root-cause`**: Investigate an issue to identify its root cause with evidence before proposing fixes. Use when debugging.
*   **`resolve-open-items`**: Research each open item (a question, conflict, review finding, or PR comment) from the available sources and return what it settled with evidence and the few decisions that need you. Use when a story review, plan, alignment check, or review leaves open items, before asking the human.

### Branch and break down
*   **`create-branch`**: Check out the latest default branch and create a new feature branch using Conventional Commits. Use when starting new work.
*   **`phase-breakdown`**: Divide a large change into small, independently verifiable phases. Use before planning implementation of a complex task.

### Plan, implement, verify
*   **`plan-implementation`**: Create a detailed implementation plan for a change, including risk-based test scenarios, and surface open questions and assumptions. Use before writing code or tests.
*   **`delegate-plan`**: Generate a self-contained prompt for another agent to execute an approved implementation plan. Use after a plan is approved and before implementation.
*   **`check-alignment`**: Verify the actual diff against the agreed plan and the project's standards, and report ALIGNED or GAPS without editing. Use after implementing a change and before review.
*   **`simplify-diff`**: Audit the work in flight for over-engineering and unnecessary code, and report the cuts that would shrink the diff without applying them. Use when a change is correct but larger than it needs to be.
*   **`refactor-code`**: Audit structural design problems and apply the behavior-preserving restructure after approval. Use when code needs restructuring rather than subtraction.
*   **`audit-tests`**: Audit an existing test suite for quality anti-patterns and produce a prioritized improvement plan. Use when test quality itself is the subject, not the tests for a specific change.
*   **`validate-commit`**: Run formatters, linters, build, and tests to confirm code is ready to commit. Use before committing.
*   **`create-commit`**: Stage the in-scope changes and commit them with a message matching the repository's convention. Use after a logical piece of work is complete and verified.

### Hand over, review, release
*   **`prepare-handover`**: Summarize completed work, key decisions, and verification evidence for a reviewer. Use at the end of an implementation thread.
*   **`review-branch`**: Review the active branch diff against its target branch. Use in a fresh thread before opening a pull request.
*   **`review-pr`**: Review another person's pull request from its link or number and draft comments for the author without posting. Use when asked to review a PR you did not write.
*   **`create-pr`**: Push the current branch and open a pull request with a synthesized title and description. Use when a reviewed branch is ready to submit.
*   **`write-prose`**: Draft and verify cold-reader-friendly human-facing prose with artifact profiles, deterministic linting, fresh-context critique, and user-local Voice Bank calibration. Use when drafting PR descriptions, review comments, RFCs, repo docs, or short updates, or calibrating personal voice exemplars.
*   **`close-out`**: Close out a ticket's loose ends after its pull requests merge: inventory the follow-ups, verify each, and on approval write ticket edits, new tickets, or branch deletions. Use when asked to close out a ticket or pull request.
*   **`distill-lessons`**: Codify durable lessons from recent work into project guidelines or documentation. Use sparingly, after a notable discovery.
*   **`triage-feedback`**: File feedback on this project's skills as GitHub issues, recording what the reporter saw without diagnosing it or proposing fixes, and linking matching issues instead of filing duplicates. Writes only after the user approves a preview. Use when you have findings, bugs, or suggestions about these skills to report.

### Orchestrate
*   **`orchestrate`**: Drive one requirement from story review to open pull requests, on one branch or a stack of branches, dispatching each lifecycle step to a fresh subagent and stopping for plan and release approval. Use only when the user explicitly asks to orchestrate or run the whole lifecycle end to end, to resume an orchestrated run, to close one out after its pull requests merge, or to address review comments on an open pull request without posting replies; never for a single step or an ordinary implementation request.

---

## Installation

```bash
python3 setup.py install
```

`install` clones this repository into `~/.local/share/agent-workflows`, checks out the newest release tag detached, and executes that tag's own `setup.py link` so installer updates take effect immediately and what you run is pinned rather than moving with a development checkout. Every merge to `main` that passes CI is tagged as the next patch release. To update, run:

```bash
python3 ~/.local/share/agent-workflows/setup.py install
```

Pass `--ref <tag>` to install a specific release instead, for example to roll back.

If you installed with `link` from a development checkout, `python3 setup.py unlink` works from any checkout (or from `~/.local/share/agent-workflows`) before switching to `python3 setup.py install`. To link a checkout directly instead (for development), use `python3 setup.py link`.

For each host whose config directory already exists, `install` and `link` install every skill and, for hosts with subagents, every agent under `agents/` (`orchestrate-step` and `prose-critic`):

| Host | Skills | Agents |
| :--- | :--- | :--- |
| Claude Code | `~/.claude/skills/` | `~/.claude/agents/<name>.md` |
| Antigravity | `~/.gemini/config/skills/` | `~/.gemini/config/agents/<name>/` (generated) |
| Copilot | `~/.copilot/skills/` | `~/.copilot/agents/<name>.agent.md` (generated) |
| Codex | `~/.agents/skills/` | `~/.codex/agents/<name>.toml` (generated) |
| Cursor | `~/.cursor/skills/` | — |
| Windsurf | `~/.windsurf/skills/` | — |

`orchestrate-step` sets `model: opus`, a Claude Code alias, so every orchestrate step runs on Opus there whatever model the session uses. Antigravity's generated `agent.md` omits `model` and sets `subagent: true`, `mainAgent: false`, and `tools: [read_file, edit_file, write_file, run_command, manage_task, search_web]` (Antigravity defaults to read-only tools when `tools` is omitted). Codex's generated file and Copilot's generated `.agent.md` drop `model`, so those hosts pick the model. `prose-critic` omits `model` (inheriting the session model) and declares read-only `tools`, which `setup.py` maps to `tools: [read_file]` on Antigravity and strips on Copilot.

Skills are symlinked, or copied where symlinks fail. Existing entries this repository did not create are skipped unless you pass `--force`:

```bash
python3 setup.py link --force   # `install` takes --force too
python3 setup.py unlink        # removes only what this repository installed (from any checkout)
```

For project-local Cursor and Windsurf rules instead of (or alongside) global skills, compile the skills into a project with:

```bash
python3 setup.py project --path /path/to/project   # writes .cursor/rules/<skill>.mdc and .windsurf/rules/<skill>.md
python3 setup.py project --path /path/to/project --clean
```

`project` inlines each skill's extra `.md` files into its rule and skips `orchestrate`, which needs subagents. It refuses to overwrite rule files it did not write unless you pass `--force`.

`orchestrate` is verified on Claude Code; other hosts are untested.

## Development

```bash
python3 -m unittest discover -s tests
```

*   Behavioral eval harness (`pass^k` across fixture tasks): [evals/README.md](evals/README.md).
