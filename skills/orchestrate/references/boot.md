# Orchestrate: Boot

Read on every invocation and touchpoint reply after Guard in `SKILL.md`. Extends `SKILL.md`.

## Locate, Lock & Status

`close-out watch` goes to `<watch>` before Locate. It is never a requirement, a stack name, or `close-out` for the current branch.

1. **Locate**: run `python3 <ctl> boot locate --message "<msg>" --branch "<current branch>"` (pass `--stack <name>` or `--provisional <path>` when explicitly named).
   - `status`: run `python3 <ctl> status [--stack <name>]` (read-only: no lock, no writes) and stop.
   - `LOCATED`: acquire lock via `python3 <ctl> lock acquire --stack <name>` (halt on `LOCKED`; `--force` only on explicit human request). Release via `python3 <ctl> lock release --stack <name>` before stopping or exiting.
   - `PROVISIONAL`: resume via `python3 <ctl> next --provisional <path> ...`, or handle `attend` (`python3 <ctl> attend --provisional <path>`) / `abandon <provisional path>`.
   - `AMBIGUOUS`: ask which stack (or new run) is meant. Exception: on `stack_branch_conflict`, do not ask when the message is `<name> close-out` or a reply to that stack's close-out stop, and `python3 <ctl> status --stack <name>` shows every layer `RELEASED`. Repeat `locate` with `--branch ""`, then pass `--stack <name> --branch ""` on every `<ctl> next` call.
   - `NOT_FOUND`: `address <PR>` bootstraps untracked PR state first (`<operations>`) before calling `<ctl> next`; `abandon <provisional path>` per below. Verbs (`narrow`, `register`, `reopen`, `close-out`, `attend`, `abandon`) are never requirements—ask for stack name. Else start a new run via `python3 <ctl> next --requirement "<text>"` (or `--requirement-file <path>`).
   - `HALT`: report and stop.
   - **Restore**: in a fresh thread or after compaction, read `decisions.md` in full before acting.
2. **Reconcile & Drift**: `<ctl> next` runs `reconcile` (using `--pr-states-json` for `RELEASED` layers) and `drift` checks automatically (also callable directly via `python3 <ctl> boot reconcile` and `python3 <ctl> boot drift`). Dirty trees, wrong/detached branch, unpushed trunk commits, or moved tips halt without mutating the worktree.
3. **`attend` & `abandon`**:
   - `attend`: downgrades an unattended run via `python3 <ctl> attend --stack <name>` (or `--provisional <path>`), logs Decisions, and continues.
   - Bare `abandon` (located stack): list paths, delete `S/stacks/<name>/` and `S/<branch>/` for every layer without touching git branches, worktrees, PRs, or gh-stack metadata; report they remain.
   - `abandon <provisional path>`: must be a direct child of `S/stacks/` starting `.start.` without `stack.json`, else halt; list its paths and remove it.

## Unattended & Opt-Ins

- **Opt-in parsing**: `python3 <ctl> near-miss --file <requirements.md>` detects `unattended` (`opt_in`, `near_miss`, `none`) plus `stacked` and `full` escalation opt-ins (word-boundary safe against words like *"attention"* or *"attendee"*).
- **Flag**: `stack.json` `unattended: true` (or before `stack.json`, a `Start` Decisions entry whose `Ruling:` begins `unattended opt-in`). Cleared only by human `attend`.
- **Report line**: lead the opt-in confirmation, each stop/halt, and the final report with: "Unattended run: branches are pushed and draft pull requests opened with no approval."
- **Budgets**: persisted in `stack.json` (`max_dispatches_per_layer: 12`, `max_dispatches_per_run: 30`, `max_wall_clock_minutes: 90`). `<ctl> next` checks (`python3 <ctl> budget check`) and increments (`python3 <ctl> budget increment`) automatically; human exit from a budget `BLOCKED` resets via `python3 <ctl> budget reset --stack <name>`. They also reset when close-out preparation and approved ticket writes start. Loop counters (`plan_redispatch`, `close_out_reinventory`, `story_rerun`) are managed via `python3 <ctl> loop`.
- **Auto-answer**: at Start, Split approval, Gate 1, and Gate 2 (after `python3 <ctl> draft lint` passes), `<ctl> next` logs Decisions (`Reply: (auto: unattended)`) and continues silently; summarize auto-answers at the next stop, halt, or final report.
- **Stops** (never auto-answer; report attended with Resume Line):
  - `BUDGET_EXCEEDED`, `LOCKED`, `BLOCKED`, Stack `blocked`, or any halt (drift, rebase conflict, moved tip, closed layer, failed Release/link);
  - `resolve` returning `STOPPED` or second transient (`vacuous resolve failure`—never auto-approve Start or Gate 1);
  - `A1`/`A1-fix`/`A1f`/`A1-verify` or `upper-check` `FAIL-UNRELATED` with any unverified `Not run:` check;
  - `large` tier, `re-plan`, Needs you item without a recommended option, Gate 2 unresolved Critical/Important or `discuss`, `<ctl> draft lint` failing twice, or any human question (taken name, failed split check, unresolved trunk).
- **Scope**: fresh runs only. `address`, `reopen`, and `close-out` always run attended.

## Decisions & Low-Level CLI

- `<ctl> next` appends every touchpoint reply or auto-answer to `decisions.md` (`## <UTC time> <touchpoint> <branch or ->` with `Reply:`, `Ruling:`, `Reason:`, `Cost if wrong:`) and appends roadblocks to `roadblocks.md`.
- Low-level subcommands remain available when inspecting or recovering state: `python3 <ctl> stack read|init|write|update`, `python3 <ctl> state read|init|write|migrate|transition`, `python3 <ctl> lock status`, `python3 <ctl> archive --stack <name>`.
