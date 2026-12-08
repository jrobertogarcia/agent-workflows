# Orchestrate: Close-out

Read on `CLOSE_OUT`, `WAITING_CLOSE_OUT_APPROVAL`, and `close-out`. Extends `SKILL.md`.

## Trigger

- Entered from Reconcile (`<boot>`) once every layer is `RELEASED` and reads `MERGED` or `CLOSED`.
- A `close-out` reply after Reconcile continues `CLOSE_OUT` or re-presents `WAITING_CLOSE_OUT_APPROVAL`; otherwise halts listing `PENDING`/`ACTIVE` layers and `OPEN` PR URLs ("merge or close them, or reply `abandon`").
- In both phases, BLOCKED sets `stack.json` `blocked` via `<ctl> stack update` and appends to stack `roadblocks.md` (Stack `blocked` rules apply).

## Close-out steps

For `inventory`, `tickets`, and `resolve` (`close-out`): omit the branch clause from the template, report to `S/stacks/<name>/reports/`, and verify after each step that branch and `HEAD` are unchanged and the tree is clean.

## `CLOSE_OUT`

1. Reset loop counter on entering `CLOSE_OUT`: `python3 <ctl> loop reset --counter close_out_reinventory --stack <name>`.
2. Dispatch `inventory` (before any re-dispatch, if `reports/inventory.md` exists, `mv -f` to `reports/inventory-previous.md` and pass it). Missing/non-numeric `Open items:` or `Inventory changes:` is transient.
3. At 0 items, report "nothing to close out" and run **Cleanup**.
4. Otherwise dispatch `resolve` (kind `question`; inputs: `inventory` report, `requirements.md`, `context.md` if any, stack `resolve.md`): verify each item's premise and smallest action, keeping `C<n>` numbering; second-to-last line `Inventory changes: <n>`.
5. If `Inventory changes:` > 0, run `python3 <ctl> loop increment --counter close_out_reinventory --stack <name>`. Only if `status` is `OK`, re-dispatch `inventory` once with `inventory-previous.md` and `resolve-close-out.md` (keeping `C<n>` numbers; failed premises become `leave`; new items numbered after last).
6. If `resolve` returns `STOPPED` or second transient, log per `<resolve>` and mark all items "premise unverified".
7. Transition `stack.json` to `WAITING_CLOSE_OUT_APPROVAL`.

**`inventory`** (skill: `close-out` steps 3–4 only; agent `orchestrate-step`; Token: `READY`):
- Inputs: `stack.json`, each layer's `S/<branch>/` + PR number, stack `requirements.md`, `context.md`, `resolve.md`, `decisions.md`, `roadblocks.md` (plus `inventory-previous.md`/`resolve-close-out.md` on re-dispatch).
- Inventory follow-ups from handover `Follow-ups` (or deviations/`Not run:`), `roadblocks.md` (`PUSHED`/fix/pending), `review.md` `defer`, deferred/Settled RECOMMEND items in both `resolve.md` files, and `## Out of scope` lines in all reports (`prev/` included, `leave` unless worth a ticket). Mark `CLOSED` layers "not shipped"; add one `branch` item per `MERGED` layer with a local branch. Smallest action per item (`ticket-new` in linked ticket's project or PR repo).
- Shape: `## Links` (+ `Missing links:`), then `## C<n>` (`C<n>: <kind> — <source> — <action>`, `Destination:`, `Read:`, `Links:`, `Missing links:`, `Text:`), second-to-last line `Open items: <n>`.

## `WAITING_CLOSE_OUT_APPROVAL`

- Present `## Links` and each `C<n>` (kind, source, action, premise verdict from `resolve-close-out.md` or "premise unverified", destination, missing links, text).
- `approve` or `approve C<n>[, C<m>]` per `close-out` step 6 (verify each named `C<n>` via `grep -m1 -E '^C<n>: (repo-edit|ticket-edit|ticket-new|draft|branch|leave) — '` on `inventory.md`; halt/reject unmatched without changing state, logging `Ruling: rejected, no such C<n>`). Any other non-`abandon` text appends to `requirements.md` under `## Close-out feedback <UTC>` and re-enters `CLOSE_OUT`. Record approved list in `decisions.md`.

## Execute

Run approved items in order (after a `tickets` BLOCKED, `retry`/`fix` restarts from step 1 using the last `WAITING_CLOSE_OUT_APPROVAL` Decisions entry):
1. **`tickets`** (if any ticket item approved; skill: `close-out` step 7 Ticket writes; agent `orchestrate-step`; Token: `DONE`; inputs: `inventory.md`, approved C numbers, `tickets-previous.md` if any; before re-dispatch `mv -f reports/tickets.md` to `tickets-previous.md`). Write only named items in order; skip items recorded `written`/`mismatch` in `tickets-previous.md`; closing lines `C<n>: <written|mismatch|skipped|draft> <URL or ->`.
2. **Brief** (if any `repo-edit` approved): skip if a `S/stacks/.start.*/requirements.md` starts with `# Close-out follow-ups: <name>` and report it; else `mktemp -d S/stacks/.start.XXXXXX` and atomically write `# Close-out follow-ups: <name>`, merged PR URLs, `## Links`, and approved `repo-edit` `## C<n>` sections. Report "To start it: in `<worktree>`, invoke orchestrate with `<provisional path>`" (do not start it here).
3. **Branch deletion**: apply `close-out` step 7 Branch deletion per approved `branch` item (`<trunk>` from `stack.json`, ignoring `<worktree>`).
4. **Final report**: print approved `draft` items verbatim, any ticket item returned as `draft`/non-duplicate `skipped`, ticket results (with `mismatch` URLs + `Text:`), brief invocation, branch deletion results (noting detached `HEAD` at `origin/<trunk>` if detached), and "who owns the leftovers is yours".
5. **Cleanup**: run `python3 <ctl> archive --stack <name>` (archives `S/stacks/<name>/` and each layer's `S/<branch>/` into `S/archive/<YYYYMMDDTHHMMSSZ>-<name>/` while leaving any brief `.start.*` folder intact), release lock, and report the stack done.
