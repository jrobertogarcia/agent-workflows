# Skills Reference

`agent-workflows` includes 21 skills organized by lifecycle phase. Use them individually in any order, or let [`orchestrate`](orchestrate.md) drive the full pipeline.

For verbatim frontmatter descriptions used by coding agents, see [AGENTS.md](../AGENTS.md).

---

## Analyze

| Skill | When to use it | Manifest |
| :--- | :--- | :--- |
| **`research-web`** | You need external evidence, trade-offs, or industry practices from multiple sources—not quick factual lookups. | [SKILL.md](../skills/research-web/SKILL.md) |
| **`review-story`** | Before planning or coding, to audit a user story or requirement for gaps, conflicts, and missing acceptance criteria. | [SKILL.md](../skills/review-story/SKILL.md) |
| **`root-cause`** | When debugging an issue and you want evidence-backed root cause analysis before proposing fixes. | [SKILL.md](../skills/root-cause/SKILL.md) |
| **`resolve-open-items`** | A story review, plan, or review left open questions or conflicts and you want them researched before asking a human. | [SKILL.md](../skills/resolve-open-items/SKILL.md) |

## Branch and Break Down

| Skill | When to use it | Manifest |
| :--- | :--- | :--- |
| **`create-branch`** | Starting new work and creating a Conventional Commits feature branch from the latest default branch. | [SKILL.md](../skills/create-branch/SKILL.md) |
| **`phase-breakdown`** | A task is too large for one pass and needs to be split into small, independently verifiable phases. | [SKILL.md](../skills/phase-breakdown/SKILL.md) |

## Plan, Implement, Verify

| Skill | When to use it | Manifest |
| :--- | :--- | :--- |
| **`plan-implementation`** | Before writing code or tests, to create a detailed plan with risk-based test scenarios and open questions. | [SKILL.md](../skills/plan-implementation/SKILL.md) |
| **`simplify-diff`** | A change works but feels larger than necessary, and you want a report of safe cuts without editing files yet. | [SKILL.md](../skills/simplify-diff/SKILL.md) |
| **`refactor-code`** | Code needs structural cleanup rather than subtraction; audits smells and applies behavior-preserving changes after approval. | [SKILL.md](../skills/refactor-code/SKILL.md) |
| **`audit-tests`** | You want to audit an existing test suite for quality anti-patterns and produce a prioritized improvement plan. | [SKILL.md](../skills/audit-tests/SKILL.md) |
| **`validate-commit`** | Before committing, to discover and run the repo's formatters, linters, build, and tests. | [SKILL.md](../skills/validate-commit/SKILL.md) |
| **`create-commit`** | A logical piece of work is verified and ready to stage and commit following the repo's commit convention. | [SKILL.md](../skills/create-commit/SKILL.md) |

## Hand Over, Review, Release

| Skill | When to use it | Manifest |
| :--- | :--- | :--- |
| **`prepare-handover`** | At the end of an implementation thread, to summarize changes, decisions, and verification evidence for a reviewer. | [SKILL.md](../skills/prepare-handover/SKILL.md) |
| **`review-branch`** | In a fresh thread before opening a PR, to review the active branch diff against its target branch. | [SKILL.md](../skills/review-branch/SKILL.md) |
| **`review-pr`** | Reviewing someone else's pull request from a link or number and drafting comments without posting them. | [SKILL.md](../skills/review-pr/SKILL.md) |
| **`create-pr`** | A reviewed branch is ready to push and open as a pull request with a synthesized title and description. | [SKILL.md](../skills/create-pr/SKILL.md) |
| **`write-prose`** | Drafting or polishing human-facing messages, review replies, PR descriptions, RFCs, docs, or status updates. | [SKILL.md](../skills/write-prose/SKILL.md) |
| **`close-out`** | After a PR merges, to inventory follow-ups, verify each premise, and prepare ticket edits, new tickets, or branch cleanup. | [SKILL.md](../skills/close-out/SKILL.md) |
| **`distill-lessons`** | Sparingly, after a notable discovery, to codify durable lessons into project guidelines or docs. | [SKILL.md](../skills/distill-lessons/SKILL.md) |
| **`triage-feedback`** | Reporting bugs or suggestions about `agent-workflows` skills as GitHub issues after previewing and approving. | [SKILL.md](../skills/triage-feedback/SKILL.md) |

## Orchestrate

| Skill | When to use it | Manifest |
| :--- | :--- | :--- |
| **`orchestrate`** | Driving one requirement end to end—from story/plan through fresh-context review to open PRs (single or stacked)—with human gates, or running `address`, `reopen`, or `close-out` on an existing run. | [SKILL.md](../skills/orchestrate/SKILL.md) |
