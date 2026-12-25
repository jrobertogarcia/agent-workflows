# Agentic Engineering Lifecycle

The lifecycle splits one requirement into phases with explicit human gates: analyze, branch, plan, implement and verify, hand over, review in a fresh thread, and release. Run each skill by hand, or let `orchestrate` drive the whole run.

---

## Overview

```mermaid
graph TD
    OR(["orchestrate (optional driver):<br>runs each step in a fresh subagent,<br>stops at the gates"])

    subgraph Analyzing ["1. Analyze"]
        RS["review-story"]
        RW["research-web"]
        RC["root-cause"]
        RO["resolve-open-items"]
    end

    CB["2. create-branch"]
    PB["3. phase-breakdown"]

    subgraph Loop ["4. Implement & verify (per phase)"]
        PI["plan-implementation"]
        G1{{"Gate: plan approval"}}
        Code["Implement"]
        V["simplify-diff · refactor-code<br>audit-tests · validate-commit · create-commit"]
        PI --> G1 --> Code --> V --> PI
    end

    PH["5. prepare-handover<br>(same thread)"]
    RB["6. review-branch<br>(fresh thread)"]
    Decide{"Verdict"}
    G2{{"Gate: release approval"}}
    CPR["7. create-pr"]
    DL["distill-lessons (as needed)"]

    Analyzing --> CB --> PB --> Loop
    Loop -->|all phases done| PH --> RB --> Decide
    Decide -->|REQUEST CHANGES| Loop
    Decide -->|APPROVE| G2 --> CPR --> DL
    OR -.-> Analyzing
```

---

## Manual Phases

Each skill's summary and manifest link are in the [Skills Reference](skills.md).

### 1. Analyze
Before touching a branch, run whichever of `review-story`, `research-web`, and `root-cause` the task needs. When a review, plan, or check leaves open items, `resolve-open-items` researches each one and returns what it settled and what needs your decision.

### 2. Branch and Break Down
`create-branch` starts the feature branch from the latest default branch; `phase-breakdown` splits a large change into small, independently verifiable phases.

### 3. Plan, Implement, Verify
For each phase, `plan-implementation` writes the plan before any code. Save the approved plan to `~/.agent-workflows/<repo>/<branch>/plan.md`; it holds the current phase's plan, replaced each phase.

Then verify as needed: `simplify-diff` for cuts, `refactor-code` for structure, `audit-tests` when the suite itself is in question, `validate-commit` before committing, and `create-commit` to commit.

### 4. Hand Over, Review, Release
`prepare-handover` closes the implementation thread, `review-branch` reviews it in a fresh one, `create-pr` opens the pull request, and `distill-lessons` records anything durable learned along the way.

* `write-prose` drafts chat messages, review comments, and replies when asked for one, listing dropped facts after the message; it drafts or polishes other prose (PR descriptions, RFCs, repo docs, status updates) only when explicitly invoked. It can use optional `~/.agent-workflows/voice.md` and never sends or posts externally.
* `triage-feedback` files feedback on these skills themselves as issues in this project's backlog.
* `review-pr` reads someone else's pull request by link and drafts comments for its author without posting.
* `close-out` sweeps a ticket's loose ends after its pull request merges, ad hoc on any ticket, writing only what is approved.

### Thread Boundary

Review quality drops as a conversation grows, so the review runs with a clean context:

1. Run `prepare-handover` in the implementation thread. It writes `~/.agent-workflows/<repo>/<branch>/handover.md`.
2. Open a new thread and run `review-branch`, which reads that handover and the requirements it links to.
3. On `REQUEST CHANGES`, resolve the findings in the implementation loop and review again. On `APPROVE`, run `create-pr`.

In these paths, `<repo>` is the main repository's directory name (shared by its worktrees) and `<branch>` is the current branch; each `/` in a branch name is a nested directory.

---

## Mapping Manual Phases to `orchestrate`

`orchestrate` automates the same lifecycle using complexity-based routing:

* **Single-PR tasks** start directly at `plan-implementation` on the codebase, create the branch after plan approval, run implementation and verification (`A1`), validate deterministically, run `review-branch` in a fresh subagent (`B`), and pause at Release approval before `create-pr`.
* **Complex or multi-PR tasks** escalate to `review-story` and `phase-breakdown` (or `stacked` / `full` when requested) and manage a stack of branches with `gh-stack`.
* **Post-release** stack rebasing, atomic pushes, and merges are covered in [Stack Maintenance](stack-maintenance.md).

For full details on prompts, gates, unattended runs, and close-out, see the [Orchestrate Guide](orchestrate.md).
