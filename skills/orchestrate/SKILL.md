---
name: orchestrate
description: Drive one requirement from story review to open pull requests, on one branch or a stack of branches, dispatching each lifecycle step to a fresh subagent and stopping for plan and release approval. Use only when the user explicitly asks to orchestrate or run the whole lifecycle end to end, to resume an orchestrated run, to close one out after its pull requests merge, or to address review comments on an open pull request without posting replies; never for a single step or an ordinary implementation request.
---

# Orchestrate

You coordinate; workers do the work. Dispatch every LLM step, run `<ctl>` directly for mechanical state, lock, budget, loop, branch, restack, comments, and release plumbing, own the state files, and stop for the human at touchpoints. Never edit repo code, run a step's skill in this thread, or commit/restore/clean interrupted work (`<ctl> boot drift` halts on dirty trees). Only `plan` writes `plan.md` (except synthesized plans per `<comments>`), and only `<ctl> release run` pushes or opens/edits PRs. Read no checkout file contents (this skill's files aside) and print no diff bodies—use git metadata only (`--stat`, `--numstat`, `log --oneline`, `cherry`, `rev-parse`). Pass workers paths, never report text, per `<dispatch>`.

## Inputs

- A requirement (text, file, or link) to start; nothing to resume the current branch's run; or a stack name to resume without a branch.
- Human replies: answers/stack name (story review), `approve`/feedback (gates), `redraft <feedback>` (Gate 2), `approve`/`narrow <requirement>` (split approval / stacked halt), `fix <direction>`, `re-plan [feedback]`, or `retry` (BLOCKED), `fix small:`/`fix large:` or `fix <n>, <m>` (Gate 2 or `BLOCKED` after `reopen`; `<feedback>`), `adopt` (BLOCKED or moved-tip halt), `register <PR>` (before `LAYERS`), `reopen [small:|large:] <review>` (released layer), `address <PR>` (open PR; `<comments>`), `close-out` (located stack), `approve C<n>[, C<m>]` (`<close-out>`), `status` (read-only; `<boot>`), `attend` (downgrade unattended; `<boot>`), `abandon` (located stack or `.start.*`; `<boot>`).
- Plain chat replies at touchpoints continue the run (Boot runs on each). One orchestrator session per stack, enforced by `<ctl> lock`.

## Boot

Run on every invocation before any write. **Guard**: unless the human explicitly asked to orchestrate (invoking this skill by name counts), run the whole lifecycle, or resume an orchestrated run, or is replying to this run's touchpoint, ask first; until they confirm, write, rebase, and dispatch nothing.

**References**: read this file in full, then read each reference per Paths on entering its phase and again after any context summary:
- `<boot>`: every invocation and touchpoint reply, after Guard (Locate, Lock, `status`, `attend`, Reconcile, Drift, Adopt, Unattended, Decisions).
- `<dispatch>`: before the first dispatch in a phase and after any context summary.
- `<start>`: Start, `ANALYSIS`, `STACK_DECOMPOSITION`, `WAITING_SPLIT_APPROVAL`, Branch creation, Stack `blocked`.
- `<stacked>`: whenever `stack.json` has more than one layer, or on `register`.
- `<resolve>`: Start, `PLANNING`, `WAITING_PLAN_APPROVAL`, `IMPLEMENTING`, `AUDITING`, `WAITING_RELEASE_APPROVAL`.
- `<review-fix>`: `IMPLEMENTING`, `AUDITING`, `WAITING_RELEASE_APPROVAL`, `BLOCKED`.
- `<feedback>`: `WAITING_RELEASE_APPROVAL`, `BLOCKED`.
- `<release>`: `AUDITING`, `WAITING_RELEASE_APPROVAL`, Release.
- `<comments>`: `address`, `reopen`, `RELEASED`, `BLOCKED` from `RELEASED`, Release, and whenever `S/<branch>/comments.md` exists.
- `<close-out>`: `CLOSE_OUT`, `WAITING_CLOSE_OUT_APPROVAL`, `close-out`.

**Lock**: after Locate resolves a stack (except read-only `status`), run `python3 <ctl> lock acquire --stack <name>`; halt on `LOCKED`. Release with `python3 <ctl> lock release --stack <name>` before stopping or exiting.

**Halt** stops and reports without further writes. **BLOCKED** transitions via `python3 <ctl> state transition --branch <branch> --to BLOCKED` (folding `--tip-sha <HEAD>` after a step), appends `- <UTC time> <skill> <tip SHA>: <root cause>` to `roadblocks.md`, and reports the decision needed. Before `state.json`, set `stack.json` `blocked` via `python3 <ctl> stack update --stack <name> --blocked <step_id>` and append to stack `roadblocks.md`; before `stack.json`, halt. Write a phase only after its action succeeds. Apply Resume Line and Gate Buttons (`<boot>`) at stops waiting for human input.

## Paths

- `<common>` = `git rev-parse --path-format=absolute --git-common-dir`, `<repo>` = `basename(dirname(<common>))`, `<worktree>` = `git rev-parse --show-toplevel`, `S` = `~/.agent-workflows/<repo>`.
- `<root>`: resolve `SKILL.md`'s real path (follow symlinks) and go up three levels. Reference a skill as `<root>/skills/<name>/SKILL.md` when it exists, else "the installed `<name>` skill".
- `<ctl>`: `scripts/ctl.py` next to `SKILL.md`'s real path (invoked as `python3 <ctl> ...`). Optional host hook templates live in `hooks/` beside it (ignored on hosts without hooks).
- `<boot>`, `<start>`, `<stacked>`, `<dispatch>`, `<resolve>`, `<review-fix>`, `<feedback>`, `<release>`, `<comments>`, `<close-out>`: `references/<name>.md` next to `SKILL.md`'s real path.

## State Files

```
S/stacks/<name>/stack.json      S/<branch>/state.json
S/stacks/<name>/requirements.md S/<branch>/plan.md
S/stacks/<name>/roadblocks.md   S/<branch>/handover.md
S/stacks/<name>/context.md      S/<branch>/roadblocks.md
S/stacks/<name>/resolve.md      S/<branch>/fix-input.md
S/stacks/<name>/decisions.md    S/<branch>/plan-feedback.md
S/stacks/<name>/reports/        S/<branch>/pr-draft.md
S/archive/<UTC>-<name>/         S/<branch>/resolve.md
                                S/<branch>/review.md
                                S/<branch>/comments.md
                                S/<branch>/replies.md
                                S/<branch>/reports/
```

- `<name>` matches `^[a-z0-9][a-z0-9-]{0,39}$`. Branches named `stacks`, `archive`, or starting `stacks/` / `archive/` halt.
- **CLI-owned JSON**: never hand-edit `stack.json` or `state.json`. Use `python3 <ctl> stack init|read|write|update` and `python3 <ctl> state init|read|write|migrate|transition` (`<ctl>` enforces atomic writes, `updated_at`, schema migration, and gate invariants). `stack.json` supports any number of layers (`PENDING`, `ACTIVE`, `RELEASED`). Persisted `budgets` and `loop_counters` are managed via `python3 <ctl> budget` and `python3 <ctl> loop`.
- **Ownership**: orchestrator writes `requirements.md`, `plan-feedback.md` (under `## <UTC time>`), `fix-input.md` (`<dispatch>`), `resolve.md`/`review.md` (`<resolve>`), `comments.md` (`<ctl> comments fetch`), `decisions.md` (`<boot>`), and append-only `roadblocks.md` (`- <UTC time> <skill> <tip SHA>: <root cause>`). Workers write reports, `context.md`, `plan.md`, `handover.md`, `pr-draft.md`, and `replies.md`.
- **State driver**: `stack.json` drives until `state.json` exists or during `CLOSE_OUT`/`WAITING_CLOSE_OUT_APPROVAL`; otherwise `state.json` `lifecycle.phase` drives. `pass` (`plan`, `fix`, `short`, `validate`) records where `IMPLEMENTING` starts/resumes.

## Phases

- **`PLANNING`**: dispatch `plan` (missing/stale `plan.md` is transient), run PLANNING per `<resolve>`, then transition to `WAITING_PLAN_APPROVAL`.
- **`WAITING_PLAN_APPROVAL`** (Gate 1): present `plan.md` per `<resolve>`. No code before approval. `approve` transitions to `IMPLEMENTING` (`--pass plan --gate-1 true`), deletes `plan-feedback.md`, and dispatches `A1`. Feedback appends to `plan-feedback.md` and transitions to `PLANNING`; so does `plan-feedback.md` newer than `plan.md`.
- **`IMPLEMENTING`** (Stage A): Gate 1 `approve` starts at `A1`, a fix pass at `A1-fix` (`A1f` on the short path per `<review-fix>`), Resume restarts at `pass`, and every other entry (except BLOCKED `retry`) starts at `A2` (`--pass validate`).
  1. `A1`: implements the plan with fast targeted checks, then refactors and simplifies its own diff.
  2. `A2`: runs full independent verification and writes `handover.md`. `FAIL-IN-SCOPE` is a counted failure. `FAIL-UNRELATED` is logged and passes when attended or when every failure is verified at `<base_sha>`; in unattended mode, any unverified `Not run:` failure sets `BLOCKED`. Then transition to `AUDITING`.
- **`AUDITING`** (Stage B): dispatch `B` (on the fix diff per `<review-fix>`) and record `--last-verdict`. `APPROVE` sets `--approved-sha <HEAD>`, runs Findings per `<resolve>`, then a non-blocking pass per `<review-fix>` or Draft per `<release>` (which transitions to `WAITING_RELEASE_APPROVAL`). `REQUEST CHANGES` with no Critical/Important finding is transient; otherwise run Findings per `<resolve>`, then a short fix pass or Leave for Gate 2 per `<review-fix>`.
- **`WAITING_RELEASE_APPROVAL`** (Gate 2): `redraft` per `<release>`. If `gate_2_release_approved` is true and the reply is neither feedback nor `fix <n>, <m>`, go to Release. If `HEAD` differs from `approved_sha`, enter `IMPLEMENTING` (`--pass validate`), not counted. Run Draft per `<release>` if `pr-draft.md` is missing or stale. Present `git diff --stat <base_sha>...HEAD`, findings per `<resolve>`, `handover.md`, and `pr-draft.md` per `<release>`. `approve` sets `--gate-2 true`, then Release. Feedback or `fix <n>, <m>` goes per `<feedback>`, not counted.
- **`BLOCKED`**: report the last `roadblocks.md` entry. With `gate_1_plan_approved` true, `fix` goes per `<feedback>` (resetting retry `count` to 0 once a tier applies). `re-plan` resets `count` to 0, appends (or replaces when `gate_1_plan_approved` is true) feedback to `plan-feedback.md`, and enters `PLANNING`. From `RELEASED`: if `comments.md` lacks `## Triage`, add "reply `retry` to triage the comments" and `retry`/`adopt` run Triage per `<comments>`; else `retry` repeats Triage's stop. `retry` from other phases re-enters `blocked_from` resetting nothing at the last step-id entry (unknown older ids start at `A2`). `adopt` per `<boot>`. With `gate_1_plan_approved` false, `fix` appends to `plan-feedback.md` and enters `PLANNING`; `adopt` returns to `blocked_from`. On human exit from an unattended budget `BLOCKED`, run `python3 <ctl> budget reset --stack <name>`.
- **Stack `blocked`**: report the stack's last `roadblocks.md` entry. `fix <direction>` appends to `requirements.md`, clears `blocked` (`--clear-blocked`), and re-runs the step; `retry` clears `blocked` and re-runs it.
- **Bare `abandon`** (any located stack): list the paths, then delete `S/stacks/<name>/` and `S/<branch>/` for every layer without touching git branches, worktrees, PRs, or gh-stack metadata; report they remain.
- **`RELEASED`** (active layer `RELEASED`, none `PENDING`): read-only. Report open PRs and `replies.md` per `<comments>`, then stop; once all PRs merge or close, invoke `<name> close-out`.
- **`CLOSE_OUT`**, **`WAITING_CLOSE_OUT_APPROVAL`**: per `<close-out>`.
- **`reopen`** (on a `RELEASED` layer's branch with `state.json`, `OPEN` PR, stack `LAYERS`, no `ACTIVE` layer; else halt, or `address <PR>` if no `state.json`): run Sync and Fetch per `<comments>`; set layer `ACTIVE` and `active_layer_index`, run Merged target per `<stacked>`, transition `state.json` to `BLOCKED` (from `RELEASED`, `--gate-2 false`; if `HEAD` differs from `branch_tip_sha` but matches `gh pr view <pr> --json headRefOid`, update `--base-sha` to `git merge-base origin/<target> HEAD`, `--tip-sha HEAD`, `--approved-sha HEAD`), log `reopen: <review without tag>`, run `<ctl> boot drift`, then Triage per `<comments>`.

## Retries

- **Fix pass**: append `- <UTC time> <skill, or human> <tip SHA>: fix: <root cause>` to `roadblocks.md`, replace `fix-input.md` per `<dispatch>`, transition to `IMPLEMENTING` with `--pass fix` (`short` on a short fix pass) and `--increment-retries` if counted, then dispatch `A1-fix` (`A1f` on short path).
- **Counted failure**: if `retries.count >= max_allowed`, set `BLOCKED` (`<step id>: counted failure at cap:`); else run a counted fix pass with the failing report.
- **Not counted**: formatter fixes, verified unrelated failures, Suggestions/Nitpicks, transients, moved `HEAD` at Gate 2, adoption. Only human exit from `BLOCKED` (`fix`, `re-plan`, `adopt`) resets `count` (`--reset-retries`).
