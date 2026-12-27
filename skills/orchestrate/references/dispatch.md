# Orchestrate: Dispatch

Read before the first subagent dispatch in a session and after any context summary. Extends `SKILL.md`.

## Worker Invocation

When `python3 <ctl> next` returns `action: "DISPATCH"`, send its `prompt` field verbatim to a fresh general-purpose subagent (no conversation history, never a fork). The prompt names `<worktree>`; the worker may start in another folder, so do not rely on its starting folder. `branch` and `release` are never subagents—run them via `<ctl> branch` and `<ctl> release`.

- **Model**: on Claude Code, pass `model: "opus"` on every dispatch. On other hosts, leave the model to the host.
- **Host capability**: if the host cannot start fresh subagents, halt: 'orchestrate needs a host that can start fresh subagents; on this host, use the skills one by one.'
- **Concurrency**: run one step at a time and change nothing until its final report arrives, **except** during restack verification (`upper-check`), where multiple moved upper layers may run concurrently—each in its own detached temporary worktree—when the host supports parallel subagents.
- **Timeout / disconnect**: if a worker may still be running, halt without re-running.
- **Return**: pass `--step <step_id> --report <report_path> --worker-reply "<reply>"` (or `--worker-reply-file <path>`) back to `python3 <ctl> next`. `<ctl> next` validates the closing `Result:` token, handles transient retries (1 retry unchanged, 2nd transient → `BLOCKED`), runs deterministic post-`A1` checks (clean tree, commit ancestry, `handover.md` `Branch tip: <HEAD>`, `## Verification`, `Not run:`), updates `branch_tip_sha`, and transitions state.

## Step Contracts

`ctl.py next` assembles the full prompt for every step below (never hand-assemble prompts; this table documents the active step-to-skill contract):

| Step | Skill | ✎ | Scope & Key Inputs | Tokens |
| :--- | :--- | :--- | :--- | :--- |
| `plan` | `plan-implementation` | | Ground directly in codebase; resolve codebase-answerable questions inline; inputs: `requirements.md`, stack `resolve.md` if any, prior `plan.md` + `plan-feedback.md` on re-plan; emits `Escalation: none\|multi-pr\|high-ambiguity`, `Branch:` (pre-branch), `Open items: <n>`. | `READY` |
| `story` | `review-story` | | Escalated path (`high-ambiguity` or `full` opt-in); input: `requirements.md`; emits `Open items: <n>`. | `READY` |
| `decompose` | `phase-breakdown` | | Escalated path (`multi-pr`, `stacked`, or after `story`); inputs: `requirements.md`, stack `resolve.md` if any; emits per-layer `Branch:` / `Scope:` and `Layers: <n>`. | `READY` |
| `resolve` | `resolve-open-items` | | Runs in-thread sequentially without nested subagent fanout (caller override for step 3); inputs: source report or `comments.md`, `requirements.md`, `plan.md`; emits `Plan changes: <n>` (`PLANNING`), `Inventory changes: <n>` (`CLOSE_OUT`), or `Item <n>:` lines (`triage`). For `CLOSE_OUT`, also writes `close-out.md`. | `SETTLED`, `NEEDS-DECISION` |
| `A1` | `create-commit`, `validate-commit`, `prepare-handover`, `refactor-code`, `simplify-diff` | ✎ | Implement `plan.md` within `Goal` and `Out of Scope` (no rigid file-list locking); inputs: `plan.md`, `requirements.md`, `resolve.md` if any; refactor/simplify changed files, run full repo checks/tests (fixing in-scope failures; base-SHA detached worktree reproduction for `FAIL-UNRELATED`; `Not run:` reporting), commit, write `handover.md`. | `DONE`, `FAIL-IN-SCOPE`, `FAIL-UNRELATED` |
| `A1-fix` / `A1f` / `A1-verify` | `create-commit`, `validate-commit`, `prepare-handover` | ✎ | Fix or verification re-entry passes within `Goal` and `Out of Scope`; inputs: `plan.md`, `requirements.md`, `resolve.md` if any, `fix-input.md` (and `comments.md` if present); run full repo checks, commit, refresh `handover.md`. | `DONE`, `FAIL-IN-SCOPE`, `FAIL-UNRELATED` |
| `B` | `review-branch` | | Fresh-context diff review (`base_sha...HEAD` or `fix_base...HEAD`) plus optional lightweight read-only targeted checks on changed files; inputs: `plan.md`, `requirements.md`, branch `resolve.md` if any, `fix-input.md` + `review.md` on fix diff; judges scope against `Goal` and `Out of Scope`; emits `Finding <n>:`, `Item <n>:`, `Open items: <n>`. | `APPROVE`, `REQUEST CHANGES` |
| `draft` | `create-pr` | | Synthesize PR title/body (`pr-draft.md`); inputs: `handover.md`, `requirements.md`, `review.md` (to surface `Suggestion`/`Nitpick` notes on `APPROVE`), parent PR URL if stacked, `pr-draft.md` + feedback on `redraft`. | `DONE` |
| `replies` | — | | Draft teammate PR comment replies (`replies.md`) without posting; inputs: `comments.md`, `plan.md`, `handover.md`. | `DONE` |
| `upper-check` | `validate-commit` | | Restack verification of moved upper layer in detached temporary worktree (read-only). | `PASS`, `FAIL-IN-SCOPE`, `FAIL-UNRELATED` |
| `inventory` | `close-out` | | Close-out steps 3–4 follow-up inventory across `stack.json`, handovers, `roadblocks.md`, `review.md`, `resolve.md`, and `## Out of scope` report lines; emits `Open items: <n>`. | `READY` |
| `tickets` | `close-out` | | Close-out step 7 ticket writes for approved `C<n>` items only; emits `C<n>: <written\|mismatch\|skipped\|draft> <URL or ->`. | `DONE` |
