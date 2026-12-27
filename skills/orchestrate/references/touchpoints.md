# Orchestrate: Touchpoints

Read on `ASK_HUMAN`, `BLOCKED`, or when presenting human replies. Extends `SKILL.md`.

## Resume Line & Gate Buttons

- **Resume Line**: end the first stop waiting for a human reply in a thread with ``To continue in a new thread, from any folder: invoke orchestrate with `<name> <your reply>` `` (`<repo>/<name>` when two repos share the name, `<provisional path>` during Start; strip `<repo>/` before passing the name to `<ctl>`), repeating only if the line changes or after a context summary. Omit for halts cleared by re-invoking, Guard/Locate/trunk questions, read-only `status`/`RELEASED` reports, and auto-answered gates.
- **Gate Buttons**: when the session has a structured question tool, offer each stop's verbs after printing chat content and Resume Line (typed verbs always work):
  - Unattended near miss: `yes`, `no`
  - Split approval: `approve`, `narrow`
  - Gate 1: `approve` ("approve, or reply in chat with feedback"; never take plan feedback via tool free-text)
  - Gate 2: `approve`, `fix`, `redraft`
  - `BLOCKED`: `fix`, `retry`, `re-plan`, `adopt`
  - Stack `blocked`: `fix`, `retry`
  After a button for `fix`, `redraft`, `narrow`, or `re-plan`, ask once in chat for its text (`re-plan` accepts "none") and treat both turns as one reply.

## Presenting Touchpoints

Use the `message`, `touchpoint`, and artifact paths returned by `python3 <ctl> next` (never paste full `plan.md` or diff bodies):

- **Start / Near-miss / Escalation**: show the near-miss prompt, or present the `story` report, Settled/Needs you lists, provisional path, and default stack name. Unanswered Needs you items proceed on their recommended option.
- **Split approval (`WAITING_SPLIT_APPROVAL`)**: present each layer's branch and scope (`approve`, `narrow <requirement>`, or discussion).
- **Gate 1 (`WAITING_PLAN_APPROVAL`)**: lead with a ≤6-line summary (**Scope**: Goal + Out of Scope; **Risks**: highest-risk Verification areas or `none stated`), then 1-line Open questions / Needs you with recommended options, absolute path to `S/<branch>/plan.md`, and Settled list from `S/<branch>/resolve.md` if any. Bare `approve` accepts each open Needs you item's recommended option.
- **Gate 2 (`WAITING_RELEASE_APPROVAL`)**: show `git diff --stat <base_sha>...HEAD`, `REQUEST CHANGES` reasons if left open, numbered findings (with `discuss` items highlighted), `handover.md` path (including any appended `Suggestion`/`Nitpick` notes from `B` `APPROVE`), `pr-draft.md` title and body verbatim (plus `Missing links` if not `"none"`), and `replies.md` verbatim when `comments.md` exists. Later re-presentations in the same thread show `pr-draft.md` verbatim plus only changed parts.
- **Triage (`reopen` / `address`)**: present numbered PR comments (source, flags, action, tier, sweep hits) and Needs you list; offer `fix <n>, <m>`, `fix small:`/`fix large:`, `re-plan`, or `adopt`.
- **Close-out (`WAITING_CLOSE_OUT_APPROVAL`)**: print the file at `page_path` verbatim, then the verbs (`approve`, `approve C<n>[, C<m>]`, `skip`, `abandon`) and Resume Line. With no page, build one from `inventory_path` per the `close-out` skill's step 6, parts 1-4.
  - After bare `approve`, print each of `accepted_items` in full from `inventory_path`, then `remaining_items` if any.
  - Before passing `approve C<n>` to `<ctl> next`, check that each named ticket item's `Text:` was shown; if not, show it and confirm first.
- **`BLOCKED` / Stack `blocked`**: report the last `roadblocks.md` entry and valid exits (`fix`, `re-plan`, `retry`, `adopt`).

## Feedback Tiers & Unattended Notes

- **Tiered replies** (Gate 2 feedback and `BLOCKED` `fix` with `gate_1_plan_approved` true): `fix small: <text>`, `fix large: <text>`, `fix <n>, <m>` (selects items from `review.md` or `comments.md`; `large` if any selected item is `large`, else `small`), or untagged text (`small`).
- **Small** runs a short fix pass (`A1f` → deterministic `<ctl> next` check → `B` on fix diff) within `plan.md`'s `Goal` and `Out of Scope`. **Large** appends to `plan-feedback.md` and re-enters `PLANNING`.
- **No unattended non-blocking fix passes**: after `B` returns `APPROVE`, `ctl.py next` deterministically appends `Suggestion`/`Nitpick` findings to `handover.md` and passes `review.md` to `draft` rather than launching a fix pass.
- **Resolve failure**: when `resolve` returns `STOPPED` or hits a second transient, attended runs present items unresearched; unattended runs stop as attended (vacuous resolve failure—never auto-approving Start or Gate 1).
