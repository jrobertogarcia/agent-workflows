# Orchestrate: Feedback Tiers

Extends `SKILL.md`. `S/<branch>/review.md` is written by Findings in `<resolve>`.

## Tiered Replies

- **Tiered**: Gate 2 feedback; `BLOCKED` `fix` with `gate_1_plan_approved` true (including `fix <n>, <m>` after `reopen`).
- **Not tiered**: Gate 1 feedback, `BLOCKED` `re-plan`, `BLOCKED` `fix` with `gate_1_plan_approved` false, `redraft`, and automatic `FAIL-IN-SCOPE` passes. `REQUEST CHANGES` is tiered per `<review-fix>`.

## Tier

- **Tagged**: `fix small: <text>` or `fix large: <text>` sets the tier directly.
- **`fix <n>, <m>`** (Gate 2, or `BLOCKED` from `RELEASED` with `S/<branch>/comments.md`):
  - Look up each number via `grep` (Item lookups in `<dispatch>`, never full reads): `Finding`/`Item` in `review.md` at Gate 2; `grep -m1 -E '^Comment <n>: '`, `Item`, and `head -1` (`Human tier:`) in `comments.md` from `BLOCKED`. If the file is missing or any number matches nothing, stop naming unmatched numbers without changing state.
  - Feedback is the selection block per Fix Input in `<dispatch>`. Each entry uses its `Item` `Tier:` (from `BLOCKED`, the human item uses `Human tier:` if not `none`; missing `Item` defaults to `small`). Reply is `large` if any selected entry is `large`, else `small`.
- **Untagged text**: `small`. Reject legacy forms (`small`, `large`, `file`/`defer`/`drop` with `N<n>`) without changing state and ask again.

## Small

- Build `fix-input.md` per `<dispatch>` and append `## Small fix <UTC time>` + that input to `S/<branch>/resolve.md` so `B` treats it as part of the plan.
- Run a fix pass per Retries (short fix pass where `<review-fix>` allows): uncounted from Gate 2, after `BLOCKED` reset, `--gate-2 false`, leaving `plan.md` and `gate_1_plan_approved` intact.
- If `A1f`/`A1-fix` stops because the fix exceeds plan bounds, `BLOCKED` lets the human reply `fix large:` or `re-plan`. `B` and Gate 2 always run again.

## Large

- Append feedback (or selection block) to `plan-feedback.md` under `## <UTC time>`.
- Transition to `PLANNING` (`--gate-2 false`), with resolve and Gate 1 per `<resolve>`.
