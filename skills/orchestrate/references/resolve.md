# Orchestrate: Open Items

Extends `SKILL.md`.

## Resolve Step

- After `story` or `plan`, dispatch `resolve` only when `Open items:` > 0; at 0, skip it. `B` tiers its own findings (no `resolve` after `B`).
- Missing or non-numeric `Open items:` (`story`, `plan`, `B`) or `Plan changes:` (`PLANNING` `resolve`) is transient.
- When `resolve` returns `STOPPED` or hits a second transient:
  - append `- <UTC time> resolve-open-items <tip SHA, or none>: <cause>` to `roadblocks.md` (`<provisional>/roadblocks.md` before stack exists);
  - **attended**: present the items unresearched without setting `BLOCKED`;
  - **unattended**: stop as attended (vacuous resolve failure—never auto-approve Start or Gate 1).

## Start

- After `story`, dispatch `resolve` (kind `question`, inputs `requirements.md` and `story` report).
- Present the `story` report, Settled/Needs you lists, and default stack name. After `mv`, move `reports/resolve-story.md` to `S/stacks/<name>/resolve.md`.
- Unanswered Needs you items proceed on their recommended option (unattended takes them automatically unless a stop applies).
- Add to instructions of every step receiving both `requirements.md` and `resolve.md`: "The human's answers in `requirements.md` override `resolve.md`; an unanswered Needs you item takes its recommended option."
- On Start's single `story` re-run (`<start>`): resolve again with the first round's Settled list ("Carry each Settled item forward unless `requirements.md` overrides it."), append `## Story re-run` + `reports/resolve-story-rerun.md` to `resolve.md`, and present again.

## PLANNING

- On entering `PLANNING`, reset `python3 <ctl> loop reset --counter plan_redispatch --branch <branch>`.
- After the entry's first `plan.md`, delete stale `S/<branch>/resolve.md` and `S/<branch>/fix-input.md`. Dispatch `resolve` on numbered Open Questions & Assumptions (with `plan.md`); on `SETTLED`/`NEEDS-DECISION`, `mv -f reports/resolve-plan.md` to `S/<branch>/resolve.md`.
- If `Plan changes:` > 0, call `python3 <ctl> loop increment --counter plan_redispatch --branch <branch>`. Only if `status` is `OK`, re-dispatch `plan` once with `S/<branch>/resolve.md` (do not resolve the second plan's open items).
- Transition to `WAITING_PLAN_APPROVAL`.

## Gate 1

- Lead with a ≤6-line summary: **Scope** (Goal + Changes files in 2–3 lines, Out of Scope in 1) and **Risks** (highest-risk Verification areas, or `none stated`); then **Open questions** (each numbered item in 1 line, plus Needs you items with recommended options), absolute path to `S/<branch>/plan.md`, and Settled list from `S/<branch>/resolve.md` if any. Never paste the full plan.
- **Unattended** (`<boot>`): if `resolve` succeeded (or was skipped at 0 items) and every Needs you item has a recommended option, record auto-answer and proceed as `approve`; otherwise stop as attended.
- Bare `approve` accepts each open Needs you item's recommended option.

## Findings

Run in `AUDITING` after `B` `APPROVE`, and after `REQUEST CHANGES` before `<review-fix>`.

- **0 findings**: delete `S/<branch>/review.md` and run Draft per `<release>`.
- **>0 findings**: atomically replace `S/<branch>/review.md` with `## Review` + `S/<branch>/reports/B.md`. A finding lacking `Item <n>:` is untiered.
- **Gate 2 presentation**: first presentation (per Re-presentation in `<release>`) shows all findings numbered most-severe first with action/tier, listing `discuss` items again as needing human call. Re-presentation after a new review shows `New` findings in full, carried findings as 1 line each, `discuss` list, and `review.md` path; otherwise note `review.md` unchanged.
- **Unresolved (unattended)**: `REQUEST CHANGES`, any `^Finding [0-9]+: (Critical|Important) ` line in `review.md`, or any `Item` with action `discuss`. Non-blocking `defer` does not stop.
