# Orchestrate: Review Comments

Extends `SKILL.md`.

## Layer state

Checks run before writes: read `gh pr view <PR> --json state,title,body,headRefName,baseRefName,headRefOid` (`OPEN`, `headRefName == current branch`), verify clean tree (drift check 0), `git fetch origin`, and `HEAD == headRefOid`; halt on any failure. Then:
- `<base_sha>` = `git merge-base origin/<baseRefName> HEAD`.
- Write synthesized `plan.md`: `## Goal` (PR title + body `## What` or first paragraph), `## Changes` (`git diff --stat <base_sha>...HEAD`), `## Out of Scope` (body statement or `"none stated"`).
- Initialize `state.json` via `python3 <ctl> state init --branch <branch> --repo <repo> --target <baseRefName> --base-sha <base_sha> --tip-sha <HEAD> --phase RELEASED --pass validate`, then `python3 <ctl> state transition --branch <branch> --to RELEASED --gate-1 true --gate-2 false --approved-sha <HEAD>`.

## Address

Handled right after Locate on `address <PR>`.

- **Stack located**: find the layer with `pr == <PR>` (else halt), require current branch == that layer's branch, check `reopen` preconditions (`RELEASED`, stack `LAYERS`, no `ACTIVE` layer), and run Layer state if `state.json` is missing.
- **No stack located (bootstrap)**: detect `<trunk>` per `<start>`. If `gh stack view --json` lists the branch, keep its `OPEN` layers bottom-first; else current branch only. Verify base chain (bottom on `<trunk>`, each upper on the layer below) and local branches exist; derive slug `<name>` (halt if `S/stacks/<name>/` or any `S/<b>/` exists). Run Layer state Checks, then write `requirements.md` (`address <PR>` + PR title/body), `python3 <ctl> stack init --stack <name> --trunk <trunk> --git-common-dir <common> --phase LAYERS --layers-json '<json>'`, Layer state writes, and log `address <PR>: bootstrapped` to stack `roadblocks.md`.

Continue with Reconcile (`<boot>`), then `reopen` with no text.

## Sync

First in `reopen` (writes nothing): `git fetch origin`; every open layer below this branch must match `origin/<b>` (else halt per LIFECYCLE section 4); on this branch and every open layer above, `git log --oneline --cherry-pick --right-only <b>...origin/<b> --not origin/<trunk>` must be empty (else halt listing commits). Never use `gh stack sync` or `gh stack push`.

## Fetch

After Sync in `reopen`, run:
```bash
python3 <ctl> comments fetch --pr <PR> --branch <branch> [--reopen-text "<text>"]
```
- `OK`: deletes stale `replies.md` and atomically writes `S/<branch>/comments.md` (`Human tier:`, `## Comments`, `## PR author comments`).
- `NO_COMMENTS`: report "no unresolved review comments" and stop without writing.
- `HALT`: report the GraphQL/fetch error and stop.

## Triage

Run in `reopen` after its state write and `<ctl> boot drift`, and on `retry`/`adopt` from `BLOCKED` (`RELEASED`) when `comments.md` lacks `## Triage`.

- Dispatch `resolve` (kind `PR comment`; inputs: `comments.md`, `plan.md`, `requirements.md`, `context.md` if any, open layers above). Add instruction: "Keep numbering. Check each comment at `HEAD` (including outdated). Mark `already answered` if `## PR author comments` answers it and `HEAD` needs no change. For each fix, sweep `HEAD` and each listed upper layer (`git grep <pattern> <branch>`), labeling hits `this diff`, `layer <branch>`, or `pre-existing` (fix only `this diff`). End each item with `Tier: small` if inside `plan.md` Goal/Changes/files (or adding a test/helper file directly required by the comment) and not Out of Scope, else `Tier: large`. End with `Item <n>:` lines."
- On `SETTLED`/`NEEDS-DECISION`, append `## Triage` + `reports/resolve-triage.md` to `comments.md`. On `STOPPED`/second transient, log per `<resolve>` and append `## Triage` + `untriaged: <cause>`.
- **Stop**: present numbered comments (source, flags, action, tier, sweep hits) and Needs you list (showing `Human tier:` if not `none`). Offer `fix <n>, <m>`, `fix small:` / `fix large:` with direction, `re-plan`, or `adopt` (if nothing to fix), summarizing what each runs.

## Review-Round Rebase Skip

In drift check 4 (`<boot>`), when `S/<branch>/comments.md` exists, `<target>` is `<trunk>`, and `base_sha` is an ancestor of `<trunk>`, pass `--skip-base-check` to `<ctl> boot drift` so the PR keeps its base.

## Adopt

On `adopt` from `BLOCKED` (`blocked_from == RELEASED`, `comments.md` has `## Triage`, `HEAD == approved_sha`): skip `<boot>` Adopt writes, log `adopt: nothing to fix`, run Replies, transition to `RELEASED` (`--reset-retries`), update stack layer per `<release>`, and report per After Release.

## Replies

Run at Gate 2 Presentation or Adopt when `comments.md` exists and `replies.md` is missing or stale (`Branch tip: != approved_sha`).

- Dispatch `replies` (agent `orchestrate-step`; inputs: `comments.md`, `plan.md`, `handover.md` if any, `git log --oneline --cherry-pick --right-only origin/<branch>...HEAD --not <base_sha>`; Token: `DONE`).
- Instructions: "Write `<replies.md path>`. Line 1: `Branch tip: <git rev-parse HEAD>`. Draft warm, casual teammate replies with no preamble or sign-off: one 1–2 sentence draft per thread headed `Comment <n>` and URL (plain words on what changed/deferred/discussed and any unfixed sweep hit; no SHAs, file paths, or field detail), plus one combined top-level draft per reviewer (short bullets for actionable bodies/comments). Skip empty/approval-only, `already answered`, and human items. Commit nothing; never post." Wrong line 1 is transient.

## Restack

Run in Release before `<ctl> release run` when open layers sit above `<branch>`. **Manual finish**: "Finish by hand per LIFECYCLE section 4 steps 4-5: restack layers above `<branch>`, fix and validate them, and push `<branch>` at `approved_sha` with them in one atomic push without editing `<branch>`; then re-invoke."

1. Run:
   ```bash
   python3 <ctl> restack run --trunk <trunk> --layer <branch> --layer <upper1> [--layer <upper2>...] --base-layer <branch> --approved-sha <approved_sha> --stack <name>
   ```
   `<ctl> restack run` snapshots pre-rebase refs, ensures `gh-stack` tracking, runs `gh stack rebase --upstack`, verifies `HEAD == approved_sha`, and checks ordered `git patch-id` parity for every moved upper layer. On `HALT`, run `python3 <ctl> restack rollback --stack <name>` if refs moved and halt with Manual finish (or moved-`HEAD` halt if `<branch>` moved).
2. For each moved upper layer `<b>`, dispatch `upper-check` (`validate-commit`, Tokens: `PASS`, `FAIL-IN-SCOPE`, `FAIL-UNRELATED`)—concurrently across multiple moved upper layers when the host supports parallel subagents—each in its own `git worktree add --detach "$(mktemp -d)" <b>` (fix/commit nothing; remove with `git worktree remove --force`; `FAIL-UNRELATED` only if reproduced at `origin/<b>`, listing unverified checks under `Not run:` and `FAIL-UNRELATED` under `## Out of scope`).
3. If any `upper-check` returns `FAIL-IN-SCOPE`, `STOPPED`, second transient, or (when unattended) `FAIL-UNRELATED` with any unverified `Not run:` check, run `python3 <ctl> restack rollback --stack <name>` and halt with Manual finish.
4. Collect `origin/<b>` lease SHAs (`--leases-json`) and upper PR numbers (`--upper-prs-json`) and pass them to `python3 <ctl> release run` for **Atomic Push** (including atomic `--force-with-lease` push and upper-layer `headRefOid` verification).

## After Release

In `RELEASED`, when `replies.md` exists, report its path and "post these now; the commits they describe are pushed".
