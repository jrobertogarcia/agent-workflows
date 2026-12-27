# Orchestrate: Close-out Watch

Read on `close-out watch`. Extends `SKILL.md`. A Claude desktop scheduled task prepares close-out for runs whose pull requests have all merged or closed since the watch was turned on, then stops for approval. Every other host uses `<name> close-out`.

## Each Run

1. Run `python3 <ctl> watch scan`. It changes nothing.
2. For each `ready` run, one at a time: acquire its lock (skip the run if `LOCKED`), run the Control Loop from step 3 until the Close-out ask or another stop, print the result, and release the lock. Pass that run's own values on every call, global options first:
   ```bash
   python3 <ctl> --state-root <state_root> --worktree <worktree> lock acquire --stack <stack_name>
   python3 <ctl> --state-root <state_root> --worktree <worktree> next --stack <stack_name> --branch "" --pr-states-json '<pr_states>'
   ```
   Pass `--pr-states-json` on the first `next` only. `--branch ""` prevents an `AMBIGUOUS` halt when the checkout is on another run's branch.
3. Report:
   - Each page as `<touchpoints>` says, headed `<repo>/<stack_name>`, with its Resume Line. If Jira could not be read, say so above the page and give the fallback: check those tickets by hand, or prepare again where Jira works by running `python3 <ctl> stack update --stack <stack_name> --phase CLOSE_OUT` in that repository and then `<stack_name> close-out` in a normal thread.
   - Each run that was archived with no follow-ups, in one line, with `<operations>`' worktree offer when it applies. Remove nothing without a reply.
   - Each run that blocked or halted, once, with its cause.
   - `unavailable` in one line: the count and the reasons.
   - Nothing ready: one line. If no run could be checked, say that instead.

**Before approval**, write nothing to Jira, GitHub, or git; only files under `~/.agent-workflows/` may change. Never answer the gate yourself.

## Replies in the Session

Acquire that run's lock and use the same arguments without `--pr-states-json`, plus `--human-reply`. When several pages were printed, the reply must name `<repo>/<stack_name>`, because two repositories can have a run with the same name. If it names none, ask which run.

## Setup

Done by the human, once:

1. Run `python3 <ctl> watch enable`. Runs that finished earlier are ignored.
2. In the Claude desktop app, create a scheduled task:
   - **Folder**: your main checkout. **Worktree**: off (the default).
   - **Schedule**: once or twice a day, for example weekdays at 9:00 and 15:00. Tasks run only while the app is open and the computer is awake.
   - **Permission mode**: your choice. "Always allow" is fine for Jira reads, `gh` reads, and the subagent. Never choose it for a Jira write tool; allow each write once.
   - **Prompt**: ``Use the orchestrate skill: `close-out watch` ``
3. Check the first run that finds something. Jira access and approval in a scheduled task's session have not been tested. (Remove that sentence once both have worked.)
   - The task read Jira without stalling on a permission prompt. If not, pause the task, run `python3 <ctl> watch scan` to list finished runs, and start each with `<stack_name> close-out`.
   - A reply in the task's session works. If not, the page is still on disk: reply `<stack_name> approve C<n>` in a new thread.

To stop, pause the task. To resume, run `watch enable` first, so runs that finished meanwhile are ignored. Running it while the watch is on also drops finished runs that were not scanned yet.
