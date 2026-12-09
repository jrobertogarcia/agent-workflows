# Orchestrate: Review Fix

Extends `SKILL.md`. Findings and `S/<branch>/review.md` are per `<resolve>`; tiers per `<feedback>`.

## Request Changes

Run in `AUDITING` after `B` `REQUEST CHANGES` + Findings (and when unattended, also after `B` `APPROVE` + Findings).

- **Blocking**: `Critical` or `Important` (from `B`'s `Finding <n>:` lines per Item lookups in `<dispatch>`).
- **Eligible**: marked `New` (every full-review finding is `New`; carried findings are never `New`) and `Item <n>:` reads `fix Tier: small`.
- **Auto-fixable**: an eligible blocking finding.
- **Non-blocking selection**: when `stack.json` `unattended` is true and `roadblocks.md` has no `short fix: non-blocking:` or `reopen:` entry, every eligible `Suggestion`/`Nitpick`; else none.
- **Continue**: if every blocking finding is auto-fixable and (on fix diff) `New blocking:` equals the blocking count, run a counted failure as a round-starting short fix pass with the selection block of auto-fixable + non-blocking findings (`short fix: non-blocking: <root cause>` when non-blocking is non-empty). Attended runs never auto-fix Suggestions/Nitpicks.
- **Otherwise**: go to Leave for Gate 2 (selecting nothing).
- **On `APPROVE` (unattended)**: if `review.md` has no blocking finding and non-blocking selection is non-empty, run an uncounted round-starting short fix pass (`short fix: non-blocking: <root cause>`); else Draft per `<release>`.

## Short Fix Pass

- **Applies to**: the pass above; Small (`<feedback>`) from Gate 2; Small from `BLOCKED` when `blocked_from` is `WAITING_RELEASE_APPROVAL`/`RELEASED` with `HEAD == approved_sha`, or `AUDITING` after `B: counted failure at cap:`; and Short Path inner passes.
- **Full Stage A from `A2`** stays for `BLOCKED` from `IMPLEMENTING`, `B` `STOPPED`/second transient, `adopt` (except `<comments>` Adopt), post-rebase re-entry, moved `HEAD` at Gate 2, and Ancestor guard failure.
- **Round-starting pass**: Retries fix pass logging `- <UTC time> <skill, or human> <tip SHA>: short fix: <root cause>` and setting `--pass short`. That `<tip SHA>` is the **fix base**.
- **Inner pass (`A2f` `FAIL-IN-SCOPE`)**: Retries fix pass logging `fix:` and keeping `--pass short`. Replace only the `## A2f` section in `fix-input.md` (per Fix Input in `<dispatch>`, keeping the original selection/goal and fix base unchanged).
- **Ancestor guard**: Short Path and `B` on fix diff require `git merge-base --is-ancestor <fix base> HEAD`. On failure, transition to `--pass validate` and run full Stage A from `A2`.

## Short Path

1. **`A1f`**: `A1` on a fix pass.
2. **`A2f`**: `A2`. `FAIL-IN-SCOPE` is a counted inner pass; `FAIL-UNRELATED` is logged and passes (except unattended with unverified `Not run:`, which sets `BLOCKED`). Transition to `AUDITING`.
3. **`B`** on the fix diff (exact condition: `pass == short` and Ancestor guard passes).

Resume (drift check 5) and `BLOCKED` `retry` at `A1f`/`A2f` continue the Short Path, subject to the Ancestor guard.

## B on the Fix Diff

- Diff scope: `git diff <fix base>...HEAD`.
- Add instruction: "Review only this diff against `fix-input.md`'s selected items: verify each is addressed and nothing else changed (`plan.md` is context). Mark findings `New` unless restating an unresolved selected finding (regressions are `New`). Carry forward verbatim each unselected, unaddressed finding from `review.md`'s `## Review`, numbered sequentially as `carried` with matching `Item` lines. Before `Open items:`, write `New blocking: <n>` (Critical/Important marked `New`)."
- Missing or non-numeric `New blocking:` is transient.

## Leave for Gate 2

- Set `--approved-sha <HEAD>` (keeping `review.md`), run Draft per `<release>` (sets `WAITING_RELEASE_APPROVAL`), not counted.
- Gate 2 leads with `REQUEST CHANGES` and why each blocking finding stopped the loop (`large`, `discuss`, `defer`, untiered, carried, unresolved, no new blocking, or held by another finding). `approve` releases with them open; `fix <n>, <m>` and tiers follow `<feedback>`.
