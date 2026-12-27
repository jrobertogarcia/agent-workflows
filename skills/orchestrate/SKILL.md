---
name: orchestrate
description: Drive one requirement from story review to open pull requests, on one branch or a stack of branches, dispatching each lifecycle step to a fresh subagent and stopping for plan and release approval. Use only when the user explicitly asks to orchestrate or run the whole lifecycle end to end, to resume an orchestrated run, to close one out after its pull requests merge, or to address review comments on an open pull request without posting replies; never for a single step or an ordinary implementation request.
---

# Orchestrate

You coordinate; workers do the work. `python3 <ctl> next` owns transition routing, worker-output validation, deterministic post-`A1` checks, budget/loop accounting, and step-prompt assembly. Dispatch every LLM step to a fresh general-purpose subagent, run `<ctl>` directly for state, lock, and release plumbing, and stop for the human at touchpoints.

Never edit repository code, run a step's skill in this thread, hand-edit `stack.json` or `state.json`, or run `git push` / `gh pr create` directly (only `python3 <ctl> release run` pushes or opens/edits PRs). Never change the main checkout's files, branch, or uncommitted work; only an existing run that already lives there continues there. Never commit, restore, or clean interrupted work (`<ctl> boot drift` halts on dirty trees). Read no checkout file contents (this skill's files aside) and print no diff bodies—use git metadata only (`--stat`, `--numstat`, `log --oneline`, `cherry`, `rev-parse`).

## Inputs

- A requirement (text, file, or link; optional `unattended`, `stacked`, or `full` opt-in) to start from any folder; nothing to resume the current branch's run; or a stack name (`<repo>/<name>` when two repos share it) to resume from any folder.
- `close-out watch`: prepare close-out for every newly finished run (sent by a scheduled task).
- Human replies: answers/stack name (Start), `approve`/feedback (gates), `redraft <feedback>` (Gate 2), `approve`/`narrow <requirement>` (split approval), `fix <direction>` / `fix small:` / `fix large:` / `fix <n>, <m>`, `re-plan [feedback]`, `retry`, `adopt`, `register <PR>`, `reopen [small:|large:] <review>`, `address <PR>`, `close-out`, `approve C<n>[, C<m>]`, `status`, `attend`, `abandon`.
- Plain chat replies at touchpoints continue the run. One orchestrator session per stack, enforced by `<ctl> lock`.

## Boot

Run on every invocation before any write. **Guard**: unless the human explicitly asked to orchestrate (invoking this skill by name counts, also from a scheduled task's prompt), run the whole lifecycle, or resume an orchestrated run, or is replying to this run's touchpoint, ask first; until they confirm, write, rebase, and dispatch nothing. **Watch**: on `close-out watch`, follow `<watch>` instead of Locate.

**References**: read this file in full, then read each reference per `## Paths` when needed and again after any context summary:
- `<boot>`: every invocation and touchpoint reply, after Guard (Repository & Worktree, Locate, Lock, `status`, `attend`, `abandon`, Reconcile, Drift, Unattended, Budgets, Decisions).
- `<dispatch>`: before the first subagent dispatch in a session and after any context summary (worker invocation, concurrency, timeouts, step contracts).
- `<touchpoints>`: on `ASK_HUMAN`, `BLOCKED`, or human replies (Resume Line, Gate Buttons, presenting Start/Split/Gate 1/Gate 2/Triage/Close-out, feedback tiers).
- `<operations>`: on `RELEASE`, stacked runs, `address`/`reopen`, restack, or `close-out`.
- `<watch>`: on `close-out watch`, its setup, or a reply in its session.

## Control Loop

1. **Boot & Lock**: resolve the repository and `<worktree>`, then locate the stack via `python3 <ctl> boot locate --message "<msg>" --branch "<current branch>"` (`<boot>`). Handle read-only `status` immediately without locking. For any located stack, acquire the lock with `python3 <ctl> lock acquire --stack <name>` (halt on `LOCKED`) and always release with `python3 <ctl> lock release --stack <name>` before stopping or exiting. In a fresh thread or after compaction, read `decisions.md` before acting.
2. **Fetch live PR states (when located)**: for stacks with `RELEASED` layers, pass live PR states (`gh pr view <pr> --json state`) via `--pr-states-json '<json>'` to `<ctl> next`.
3. **Call `ctl.py next`**:
   ```bash
   python3 <ctl> next [--stack <name>] [--provisional <path>] [--branch <branch>] [--requirement "<text>" | --requirement-file <path>] [--human-reply "<text>" | --human-reply-file <path>] [--step <id>] [--report <path>] [--worker-reply "<text>" | --worker-reply-file <path>] [--pr-states-json '<json>'] [--release-result-json '<json>'] [--trunk <trunk>]
   ```
4. **Act on `action`**:
   - **`DISPATCH`**: send the returned `prompt` verbatim to a fresh general-purpose subagent (`<dispatch>`). When it returns, feed `--step <step_id> --report <report_path> --worker-reply "<reply>"` (or `--worker-reply-file`) back to `python3 <ctl> next`.
   - **`ASK_HUMAN`**: present `touchpoint` content per `<touchpoints>` (with Resume Line and Gate Buttons when applicable), release lock, and stop.
   - **`RELEASE`**: execute the exact `python3 <ctl> release run ...` command returned by `<ctl> next` (`<operations>`), then feed its JSON output back via `--release-result-json '<json>'` to `python3 <ctl> next`.
   - **`BLOCKED`** or **`HALT`**: report the reason and decision needed (`<boot>` / `<touchpoints>`), release lock, and stop.
   - **`DONE`**: report the final summary (including `replies.md` or close-out results when present), release lock, and stop.

## Paths

- `<worktree>`: the run's worktree, resolved per `<boot>`; the session's folder may be elsewhere. From it: `<common>` = `git -C <worktree> rev-parse --path-format=absolute --git-common-dir`, `<repo>` = `basename(dirname(<common>))`, `S` = `~/.agent-workflows/<repo>`.
- Run every command against `<worktree>`: `python3 <ctl> --worktree <worktree> <command>` (global options before the subcommand, also where these files omit them), `git -C <worktree>`, and `gh` from inside it.
- `<root>`: resolve `SKILL.md`'s real path (follow symlinks) and go up three levels. Reference a skill as `<root>/skills/<name>/SKILL.md` when it exists, else "the installed `<name>` skill".
- `<ctl>`: `scripts/ctl.py` next to `SKILL.md`'s real path (invoked as `python3 <ctl> ...`). Optional host hook templates live in `hooks/` beside it (ignored on hosts without hooks).
- `<boot>`, `<dispatch>`, `<touchpoints>`, `<operations>`, `<watch>`: `references/<name>.md` next to `SKILL.md`'s real path.

## State Files

```
S/stacks/<name>/stack.json      S/<branch>/state.json
S/stacks/<name>/requirements.md S/<branch>/plan.md
S/stacks/<name>/roadblocks.md   S/<branch>/handover.md
S/stacks/<name>/resolve.md      S/<branch>/roadblocks.md
S/stacks/<name>/decisions.md    S/<branch>/fix-input.md
S/stacks/<name>/inventory.md    S/<branch>/plan-feedback.md
S/stacks/<name>/close-out.md    S/<branch>/pr-draft.md
S/stacks/<name>/worktree.txt    S/<branch>/resolve.md
S/stacks/<name>/reports/        S/<branch>/review.md
S/archive/<UTC>-<name>/         S/<branch>/comments.md
                                S/<branch>/replies.md
                                S/<branch>/reports/
```

- `<name>` matches `^[a-z0-9][a-z0-9-]{0,39}$`. Branches named `stacks`, `archive`, or starting `stacks/` / `archive/` halt.
- **CLI-owned JSON**: never hand-edit `stack.json` or `state.json`. `<ctl> next` (and low-level `<ctl> stack`, `<ctl> state`, `<ctl> budget`, `<ctl> loop`) enforce atomic writes, schema_version 1 auto-migration, and gate invariants.
- **State driver**: `stack.json` drives until `state.json` exists or during `CLOSE_OUT`/`WAITING_CLOSE_OUT_APPROVAL`; otherwise `state.json` `lifecycle.phase` drives. `pass` (`plan`, `fix`, `short`, `verify`) records where `IMPLEMENTING` starts or resumes.

## Lifecycle

- **Default 1-PR fast path**: pre-branch `plan` (grounds directly in the codebase, resolves codebase-answerable questions inline, emits `Escalation: none | multi-pr | high-ambiguity` and `Branch: <name>`) → `resolve` (if `Open items > 0`) → Gate 1 (`WAITING_PLAN_APPROVAL`) → branch creation → `A1` (implement within `Goal` / `Out of Scope`, refactor/simplify, run full repo checks/tests, commit, write `handover.md`) → deterministic `<ctl> next` post-`A1` check (clean tree, ancestry, `handover.md` `Branch tip: <HEAD>`, `## Verification`, `Not run:`) → `B` (fresh-context review + optional read-only targeted checks; on `APPROVE`, `<ctl> next` appends `Suggestion`/`Nitpick` notes to `handover.md` and passes `review.md` to `draft`) → `draft` → Gate 2 (`WAITING_RELEASE_APPROVAL`) → `<ctl> release run`.
- **Escalated path**: `high-ambiguity` or `full` opt-in routes to `story` → `resolve` → `decompose`; `multi-pr` or `stacked` opt-in routes directly to `decompose` → Split approval → `gh-stack` multi-layer execution.
- **Fix & re-entry paths**: blocking `REQUEST CHANGES` (small `New` findings) or Gate 2 `fix small:` runs `A1f` → deterministic `<ctl> next` check → `B` (on fix diff). Re-entry (`adopt`, post-rebase, moved `HEAD` at Gate 2) runs `A1-verify` → deterministic `<ctl> next` check → `B`.
