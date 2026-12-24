# Agentic Engineering Workflows

Skills for delivering software with coding agents through explicit, human-gated phases: analysis, planning, implementation, verification, fresh-thread review, and release. Use the skills one by one, or let `orchestrate` drive a requirement end to end, on one branch or a stack of branches.

*   [LIFECYCLE.md](LIFECYCLE.md): the phases, thread boundaries, orchestrated mode, and stack maintenance.
*   [AGENTS.md](AGENTS.md): the routing index for coding agents.

---

## Skills Index

### Analyze
*   **`research-web`**: Research how people handle a problem in practice, current best practices, and trade-offs, from official and independent sources. Use when a decision needs external evidence or the user asks something like 'how do people handle this?', not for quick factual lookups.
*   **`review-story`**: Audit a user story for gaps, conflicts, and missing detail. Use before planning or implementing a requirement.
*   **`root-cause`**: Investigate an issue to identify its root cause with evidence before proposing fixes. Use when debugging.
*   **`resolve-open-items`**: Research each open item (a question, conflict, review finding, or PR comment) from the available sources and return what it settled with evidence and the few decisions that need you. Use when a story review, plan, alignment check, or review leaves open items, before asking the human.

### Branch and break down
*   **`create-branch`**: Check out the latest default branch and create a new feature branch using Conventional Commits. Use when starting new work.
*   **`phase-breakdown`**: Divide a large change into small, independently verifiable phases. Use before planning implementation of a complex task.

### Plan, implement, verify
*   **`plan-implementation`**: Create a detailed implementation plan for a change, including risk-based test scenarios, and surface open questions and assumptions. Use before writing code or tests.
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
*   **`write-prose`**: Draft or polish human-facing prose (chat messages, review comments, replies, PR descriptions, RFCs, repo docs, or status updates). Use without being named when the user asks for a draft of a message, comment, or reply they will send to someone, such as 'draft a reply to this comment'. For any other writing (PR descriptions, RFCs, READMEs, docs, commit messages, code comments), use only when explicitly invoked by the user or by caller skills (create-pr, review-pr), never automatically.
*   **`close-out`**: Close out a ticket's loose ends after its pull requests merge: inventory the follow-ups, verify each, and on approval write ticket edits, new tickets, or branch deletions. Use when asked to close out a ticket or pull request.
*   **`distill-lessons`**: Codify durable lessons from recent work into project guidelines or documentation. Use sparingly, after a notable discovery.
*   **`triage-feedback`**: File feedback on this project's skills as GitHub issues, recording what the reporter saw without diagnosing it or proposing fixes, and linking matching issues instead of filing duplicates. Writes only after the user approves a preview. Use when you have findings, bugs, or suggestions about these skills to report.

### Orchestrate
*   **`orchestrate`**: Drive one requirement from story review to open pull requests, on one branch or a stack of branches, dispatching each lifecycle step to a fresh subagent and stopping for plan and release approval. Use only when the user explicitly asks to orchestrate or run the whole lifecycle end to end, to resume an orchestrated run, to close one out after its pull requests merge, or to address review comments on an open pull request without posting replies; never for a single step or an ordinary implementation request.

---

## Installation

Install and update the skills with your coding agent's own commands:

| Host | Install | Update |
| :--- | :--- | :--- |
| Claude Code | `claude plugin marketplace add jrobertogarcia/agent-workflows`, then `claude plugin install agent-workflows@agent-workflows` | `claude plugin update agent-workflows@agent-workflows` |
| Codex (untested) | `codex plugin marketplace add jrobertogarcia/agent-workflows`, then `codex plugin add agent-workflows@agent-workflows` | `codex plugin marketplace upgrade agent-workflows` |
| Copilot (untested) | `copilot plugin marketplace add jrobertogarcia/agent-workflows`, then `copilot plugin install agent-workflows@agent-workflows` | `copilot plugin marketplace update agent-workflows`, then `copilot plugin update agent-workflows` |
| Antigravity (untested) | `agy plugin install https://github.com/jrobertogarcia/agent-workflows` | `agy plugin uninstall agent-workflows`, then the install command |
| Cursor, Devin, others | `npx skills add jrobertogarcia/agent-workflows --skill '*' -g -a cursor devin` | `npx skills update -g` |

*   Antigravity needs App 2.29.0 or CLI 1.5.9 or later.
*   For another host, replace `cursor devin` with its [`skills`](https://github.com/vercel-labs/skills) agent name. `npx skills update -g` updates every global skill you have, not only these; add `--discover` to pick up new skills.
*   Claude Code prefixes plugin commands with the plugin name, for example `/agent-workflows:orchestrate`.
*   `orchestrate` and `review-pr` need a host that can start subagents. On Claude Code, `orchestrate` runs every step on Opus; other hosts pick the model.
*   Every merge to `main` that passes CI is tagged as the next patch release. Plugins follow `main`.

### Moving from `setup.py`

`setup.py install` now only prints the commands above. Remove its old copies before installing the plugin, or every skill appears twice:

```bash
python3 ~/.local/share/agent-workflows/setup.py unlink
```

From a development checkout, run `python3 setup.py unlink` instead. Either one removes what this repository installed from any checkout, including the agents and Windsurf skills of older versions, and keeps your own files. Finish or pause active `orchestrate` runs first.

## Development

```bash
python3 setup.py link      # symlink this checkout's skills into each detected host; --force replaces your own entries
python3 setup.py unlink
python3 -m unittest discover -s tests
```

`link` covers Claude Code, Antigravity, Copilot, Codex, and Cursor, and copies the skills where symlinks fail.

*   Behavioral eval harness (`pass^k` across fixture tasks): [evals/README.md](evals/README.md).
