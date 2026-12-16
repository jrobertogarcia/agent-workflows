# Agentic Engineering Capabilities Index

<!-- Focus: AI Agent Parser Entry Point -->
This file contains the structured skills registry and routing index for coding agents using this repository.

*   **For Human Onboarding & Installation**: Refer to [README.md](README.md).
*   **For Agentic Engineering Lifecycle & Thread Boundary Guidelines**: Refer to [LIFECYCLE.md](LIFECYCLE.md).

---

## 1. Directory Structure

*   `skills/`: Contain individual coding-agent skill prompt manifests. Each subdirectory represents a skill and contains a `SKILL.md` file.
*   `agents/`: Agent definitions that `setup.py` installs for hosts with subagents. Each subdirectory holds an `agent.md`; `orchestrate-step` is the generic worker that runs one self-contained step prompt (on Opus on Claude Code), and `prose-critic` is the read-only prose review subagent (inherits the session model).
*   `setup.py`: Platform-agnostic installation utility script (refer to [README.md](README.md) for execution commands).

Plan-mode direction in plan-producing skills is prose, not frontmatter, and is expected to no-op on hosts without such a mode.

---

## 2. Core Agent Skills Registry

Below is the structured list of the 24 core skills managed by this repository. Coding agents should trigger these prompts when performing the corresponding lifecycle tasks.

Frontmatter `description` in each SKILL.md is authoritative; keep this table and README in sync when editing descriptions.

Commands in skills:
- Pin the exact command only for irreversible or remote-visible actions (push, force or reset, PR create) and for commands whose output is parsed (`--json` fields).
- Otherwise state the intent and its success check.
- Ship a script only for multi-step logic that must behave the same every time or that agents keep rewriting.

| Skill Name (Identifier) | Target Globs | Focus & Prompt Trigger Condition | Prompt Manifest |
| :--- | :--- | :--- | :--- |
| **`gather-context`** | `**/*` | Gather and organize context for a given file, folder, or component before planning or coding. Use when starting work on unfamiliar code. | [SKILL.md](skills/gather-context/SKILL.md) |
| **`research-web`** | `**/*` | Research current best practices and trade-offs from authoritative sources. Use when a decision needs external evidence. | [SKILL.md](skills/research-web/SKILL.md) |
| **`review-story`** | `**/*` | Audit a user story for gaps, conflicts, and missing detail. Use before planning or implementing a requirement. | [SKILL.md](skills/review-story/SKILL.md) |
| **`root-cause`** | `**/*` | Investigate an issue to identify its root cause with evidence before proposing fixes. Use when debugging. | [SKILL.md](skills/root-cause/SKILL.md) |
| **`resolve-open-items`** | `**/*` | Research each open item (a question, conflict, review finding, or PR comment) from the available sources and return what it settled with evidence and the few decisions that need you. Use when a story review, plan, alignment check, or review leaves open items, before asking the human. | [SKILL.md](skills/resolve-open-items/SKILL.md) |
| **`create-branch`** | `**/*` | Check out the latest default branch and create a new feature branch using Conventional Commits. Use when starting new work. | [SKILL.md](skills/create-branch/SKILL.md) |
| **`phase-breakdown`** | `**/*` | Divide a large change into small, independently verifiable phases. Use before planning implementation of a complex task. | [SKILL.md](skills/phase-breakdown/SKILL.md) |
| **`plan-implementation`** | `**/*` | Create a detailed implementation plan for a change, including risk-based test scenarios, and surface open questions and assumptions. Use before writing code or tests. | [SKILL.md](skills/plan-implementation/SKILL.md) |
| **`delegate-plan`** | `**/*` | Generate a self-contained prompt for another agent to execute an approved implementation plan. Use after a plan is approved and before implementation. | [SKILL.md](skills/delegate-plan/SKILL.md) |
| **`check-alignment`** | `**/*` | Verify the actual diff against the agreed plan and the project's standards, and report ALIGNED or GAPS without editing. Use after implementing a change and before review. | [SKILL.md](skills/check-alignment/SKILL.md) |
| **`create-commit`** | `**/*` | Stage the in-scope changes and commit them with a message matching the repository's convention. Use after a logical piece of work is complete and verified. | [SKILL.md](skills/create-commit/SKILL.md) |
| **`audit-tests`** | `**/*` | Audit an existing test suite for quality anti-patterns and produce a prioritized improvement plan. Use when test quality itself is the subject, not the tests for a specific change. | [SKILL.md](skills/audit-tests/SKILL.md) |
| **`simplify-diff`** | `**/*` | Audit the work in flight for over-engineering and unnecessary code, and report the cuts that would shrink the diff without applying them. Use when a change is correct but larger than it needs to be. | [SKILL.md](skills/simplify-diff/SKILL.md) |
| **`refactor-code`** | `**/*` | Audit structural design problems and apply the behavior-preserving restructure after approval. Use when code needs restructuring rather than subtraction. | [SKILL.md](skills/refactor-code/SKILL.md) |
| **`prepare-handover`** | `**/*` | Summarize completed work, key decisions, and verification evidence for a reviewer. Use at the end of an implementation thread. | [SKILL.md](skills/prepare-handover/SKILL.md) |
| **`review-branch`** | `**/*` | Review the active branch diff against its target branch. Use in a fresh thread before opening a pull request. | [SKILL.md](skills/review-branch/SKILL.md) |
| **`review-pr`** | `**/*` | Review another person's pull request from its link or number and draft comments for the author without posting. Use when asked to review a PR you did not write. | [SKILL.md](skills/review-pr/SKILL.md) |
| **`create-pr`** | `**/*` | Push the current branch and open a pull request with a synthesized title and description. Use when a reviewed branch is ready to submit. | [SKILL.md](skills/create-pr/SKILL.md) |
| **`write-prose`** | `**/*` | Draft and verify cold-reader-friendly human-facing prose with artifact profiles, deterministic linting, fresh-context critique, and user-local Voice Bank calibration. Use when drafting PR descriptions, review comments, RFCs, repo docs, or short updates, or calibrating personal voice exemplars. | [SKILL.md](skills/write-prose/SKILL.md) |
| **`distill-lessons`** | `**/*` | Codify durable lessons from recent work into project guidelines or documentation. Use sparingly, after a notable discovery. | [SKILL.md](skills/distill-lessons/SKILL.md) |
| **`triage-feedback`** | `**/*` | File feedback on this project's skills as GitHub issues, recording what the reporter saw without diagnosing it or proposing fixes, and linking matching issues instead of filing duplicates. Writes only after the user approves a preview. Use when you have findings, bugs, or suggestions about these skills to report. | [SKILL.md](skills/triage-feedback/SKILL.md) |
| **`validate-commit`** | `**/*` | Run formatters, linters, build, and tests to confirm code is ready to commit. Use before committing. | [SKILL.md](skills/validate-commit/SKILL.md) |
| **`close-out`** | `**/*` | Close out a ticket's loose ends after its pull requests merge: inventory the follow-ups, verify each, and on approval write ticket edits, new tickets, or branch deletions. Use when asked to close out a ticket or pull request. | [SKILL.md](skills/close-out/SKILL.md) |
| **`orchestrate`** | `**/*` | Drive one requirement from story review to open pull requests, on one branch or a stack of branches, dispatching each lifecycle step to a fresh subagent and stopping for plan and release approval. Use only when the user explicitly asks to orchestrate or run the whole lifecycle end to end, to resume an orchestrated run, to close one out after its pull requests merge, or to address review comments on an open pull request without posting replies; never for a single step or an ordinary implementation request. | [SKILL.md](skills/orchestrate/SKILL.md) |
