# Orchestrate: Boot

Read on every invocation and touchpoint reply after Guard in `SKILL.md`. Extends `SKILL.md`.

## Boot

1. **Locate**: run `python3 <ctl> boot locate --message "<msg>" --branch "<current branch>"` (pass `--stack <name>` or `--provisional <path>` when explicitly named).
   - `LOCATED`: stack found (`git_common_dir` verified/backfilled).
     - `status`: run `python3 <ctl> status --stack <name>` (read-only: no lock, no writes) and stop.
     - Lock: `python3 <ctl> lock acquire --stack <name>` (halt on `LOCKED`; `--force` only on explicit human request). Release via `python3 <ctl> lock release --stack <name>` before stopping/exiting.
     - `attend`: run `python3 <ctl> attend --stack <name>`, log Decisions (`Ruling: downgraded to attended`), and continue/report.
     - Handle `abandon` and `address` right after Locate.
   - `PROVISIONAL`: handle `attend` (`python3 <ctl> attend --provisional <path>`) or `abandon <provisional path>`; else resume Start (`<start>`).
   - `AMBIGUOUS`: ask which stack (or new run) is meant.
   - `NOT_FOUND`: `status` runs `python3 <ctl> status` and stops; `address <PR>` goes to `<comments>`; `abandon <provisional path>` per below. Verbs (`narrow`, `register`, `reopen`, `close-out`, `attend`, `abandon`) are never requirements—ask for stack name. Else start a new run if a requirement was given, or ask.
   - `HALT`: report and stop.
   - **Restore**: in a fresh thread or after compaction, read `decisions.md` in full before acting.
2. **Reconcile**: for a located stack, fetch live PR states for `RELEASED` layers (`gh pr view <pr> --json state`) and run `python3 <ctl> boot reconcile --stack <name> --pr-states-json '<json>'`.
   - Handle `HALT` (e.g. closed layer per `<stacked>`) by reporting and stopping.
   - If reconcile transitioned `stack.json` to `CLOSE_OUT`, continue per `<close-out>`.
   - With more than one layer, run Merged target in `<stacked>`.
   - Handle `reopen` and `close-out` right after Reconcile.
3. **Drift checks** (for an `ACTIVE` layer with `state.json`): run `python3 <ctl> boot drift --stack <name>` (add `--skip-base-check` when Review-Round Rebase Skip in `<comments>` applies).
   - `HALT`: report the failing check (check 0 dirty tree/in-progress git op, check 1 wrong/detached branch, or check 3(b) moved tip with commit summary for `adopt`). On `adopt` after check 3(b), run Adopt below instead of halting.
   - `OK`: checks 0–4 passed (including interrupted-step check 3(a) tip update). If `phase` is `IMPLEMENTING`, **Resume** at `pass` (`A1`, `A1-fix`, `A1f` per `<review-fix>`, or `A2`), not counted; `A1` steps skip committed work.
   - `NEEDS_REBASE`: `<target>` passed `base_sha`. If `unpushed_trunk_commits` is non-empty, halt without rebasing. If `<target>` is a layer, or `<trunk>` with `upstream_rewritten` true (or after a squash-merged lower layer), run Upstack rebase in `<stacked>`. Else rebase onto `<ref>` (`origin/<trunk>` if local `<trunk>` is behind, else `<trunk>`: `git rebase <ref>` if `base_sha` is an ancestor, else `git rebase --onto <ref> <base_sha>`). On conflict, abort (`gh stack rebase --abort` or `git rebase --abort`) and set `BLOCKED` naming conflicting files and manual rebase command with "do not push this branch, then reply `adopt`" (only `adopt` exits). After a clean rebase, run `python3 <ctl> state transition` with `--base-sha <new base SHA> --tip-sha <HEAD>` (if `pass` was `short`, set `--pass fix`); from `AUDITING`/`WAITING_RELEASE_APPROVAL`, enter `IMPLEMENTING` (`--pass validate`); in `IMPLEMENTING`, Resume; else if `gate_1_plan_approved`, dispatch `A2` alone.

**Adopt** (reply after drift check 3(b) halt or in `BLOCKED`): compute `<base>` = `git merge-base <target> HEAD` (or `git merge-base origin/<trunk> HEAD` if `<target>` is `<trunk>` and it descends from `<base>`), append to `roadblocks.md`, and transition via `python3 <ctl> state transition --branch <branch> --to IMPLEMENTING --pass validate --base-sha <base> --tip-sha <HEAD> --clear-approved-sha` (adding `--reset-retries` when exiting `BLOCKED`; unless `<comments>` runs Triage or Adopt).

**`abandon <provisional path>`**: resolve relative to `S/stacks/`; must be a direct child starting `.start.` without `stack.json`, else halt. List its paths and `rm -rf -- "<path>"`.

## Resume Line

- End the first stop waiting for a human reply in a thread with ``To continue in a new thread: in `<worktree>`, invoke orchestrate with `<your reply>` `` (prefix with `<name> ` before `state.json` exists or in `CLOSE_OUT`/`WAITING_CLOSE_OUT_APPROVAL`, or `<provisional path> ` during Start), and repeat only if the line changes or after a context summary.
- Omit for halts cleared by re-invoking, Guard/Locate/trunk questions, read-only `status`/`RELEASED` reports, and auto-answered gates.

## Gate Buttons

- When the session has a structured question tool, offer each stop's verbs after printing chat content and resume line (typed verbs always work):
  - Unattended near miss: `yes`, `no`
  - Split approval: `approve`, `narrow`
  - Gate 1: `approve` ("approve, or reply in chat with feedback"; never take plan feedback via tool free-text)
  - Gate 2: `approve`, `fix`, `redraft`
  - BLOCKED: `fix`, `retry`, `re-plan`, `adopt`
  - Stack `blocked`: `fix`, `retry`
- After a button for `fix`, `redraft`, `narrow`, or `re-plan`, ask once in chat for its text (`re-plan` accepts "none") and treat both turns as one reply. All other verbs stay typed.

## Unattended

- **Flag**: `stack.json` `unattended: true` (or before `stack.json`, a `Start` Decisions entry whose `Ruling:` begins `unattended opt-in`). Set only at Start via `<ctl> near-miss` opt-in or near-miss `yes`; cleared only by human `attend` (`python3 <ctl> attend --stack <name>` or `--provisional <path>`).
- **Report line**: lead the opt-in confirmation, each stop/halt, and the final report with: "Unattended run: branches are pushed and draft pull requests opened with no approval."
- **Budgets**: persisted in `stack.json` (`max_dispatches_per_layer: 12`, `max_dispatches_per_run: 30`, `max_wall_clock_minutes: 90`). Check before every dispatch (`python3 <ctl> budget check --stack <name> [--branch <branch>]`), increment on launch (`python3 <ctl> budget increment --stack <name> [--branch <branch>]`), halt as `BLOCKED`/Stack `blocked` on `BUDGET_EXCEEDED`, and reset via `python3 <ctl> budget reset --stack <name>` on human exit from budget `BLOCKED`.
- **Auto-answer**: at Start (default name + recommended Needs you), Split approval (`approve` after `<stacked>` checks), Gate 1 (`approve` per `<resolve>`), and Gate 2 (`approve` after `<ctl> draft lint` passes), log Decisions (`Reply: (auto: unattended)`) and continue silently; summarize auto-answers at the next stop, halt, or final report.
- **Stops** (never auto-answer; report attended with Resume Line):
  - `BUDGET_EXCEEDED`, `LOCKED`, `BLOCKED`, Stack `blocked`, or any halt (drift, rebase conflict, moved tip, closed layer, failed Release/link);
  - `resolve` returning `STOPPED` or second transient (vacuous resolve failure—never auto-approve Start or Gate 1);
  - `A2` or `upper-check` `FAIL-UNRELATED` with any unverified `Not run:` check;
  - `large` tier, `re-plan`, Needs you item without a recommended option, Gate 2 unresolved Critical/Important or `discuss`, `<ctl> draft lint` failing twice, or any human question (taken name, failed split check, unresolved trunk).
- **Scope**: fresh runs only. `address`, `reopen`, and `close-out` always run attended.

## Decisions

On every touchpoint reply or auto-answer (after Locate, before acting), append via silent heredoc to `S/stacks/<name>/decisions.md` (or `<provisional>/decisions.md` during Start):
```
## <UTC time> <touchpoint> <branch or ->
Reply: <verbatim reply, or (auto: unattended)>
Ruling: <what you apply>
Reason: <one line>
Cost if wrong: <one line>
```
`<touchpoint>` is the phase (`stack.json` `blocked`/`phase`, `state.json` `lifecycle.phase`), `Start`, or the verb (`address`, `register`, `close-out`, `attend`, `abandon`). Halts cleared by re-invoking and bare button clicks write no entry.
