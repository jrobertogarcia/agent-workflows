# Orchestrate: Operations

Read on `RELEASE`, stacked runs, `address`/`reopen`, restack, or `close-out`. Extends `SKILL.md`.

## Release (`RELEASE` Action)

Only `python3 <ctl> release run` pushes refs or opens/edits pull requests. When `python3 <ctl> next` returns `action: "RELEASE"`:

1. Run the exact `python3 <ctl> release run ...` command returned in the payload (it enforces `--draft` before `gh pr create` whenever unattended, checks `git cherry`, performs single-branch or atomic multi-layer push, runs `gh stack link` when stacked, and verifies live PR state, `baseRefName`, `headRefOid`, `isDraft`, and stack membership).
2. Feed the JSON output back via `python3 <ctl> next --stack <name> --release-result-json '<json>'`.
   - `OK` or `ALREADY_MERGED`: `<ctl> next` transitions the layer to `RELEASED` and advances to the next `PENDING` layer (if any).
   - `PUSHED`: `<ctl> next` logs `PUSHED` at `approved_sha` and stops so the human can open the PR manually; next invocation resumes Release with `--skip-text-check`.
   - `HALT`: `<ctl> next` logs the error to `roadblocks.md` without setting `BLOCKED` or clearing `gate_2_release_approved`; next invocation resumes Release once fixed.
3. Unattended draft linting runs automatically in `<ctl> next` via `python3 <ctl> draft lint` (retrying `draft` once on `FAIL`, stopping as attended at Gate 2 on second `FAIL`).

## Stacked Work & Restack

- **Branch plumbing**: `<ctl> next` invokes `python3 <ctl> branch fresh-trunk` and `python3 <ctl> branch create` for trunk and stacked parent branches.
- **`register <PR>`**: before `LAYERS` with no `RELEASED` layer, pass `--human-reply "register <PR>"` to `<ctl> next` to register an existing `OPEN` PR on `<trunk>` as layer 0.
- **Restack**: when releasing a layer with open upper layers, `<ctl> next` runs `python3 <ctl> restack run` (snapshotting refs, rebasing upper layers bottom-up, verifying `HEAD == approved_sha` and ordered `git patch-id` parity), then dispatches `upper-check` for each moved upper layer (concurrently when the host supports parallel subagents). On failure, `<ctl> next` runs `python3 <ctl> restack rollback --stack <name>` and halts with manual finish instructions. Never use `gh stack sync` or `gh stack push` directly during review rounds.

## PR Review Comments (`address` / `reopen`)

- **`address <PR>`** and **`reopen [small:|large:] <review>`** always run attended. Pass them via `--human-reply` to `python3 <ctl> next`.
- `<ctl> next` verifies clean tree and remote sync, fetches unresolved threads via `python3 <ctl> comments fetch`, triages comments with `resolve` (judging `Tier: small` against `plan.md`'s `Goal` and `Out of Scope` with no rigid file-list locking), skips trunk rebase during review rounds (`--skip-base-check`), and dispatches `replies` to write `S/<branch>/replies.md`.
- In `RELEASED`, when `replies.md` exists, report its path and "post these now; the commits they describe are pushed". Never post replies yourself.

## Close-out (`close-out`)

- Entered automatically when Reconcile sees all layers `RELEASED` and `MERGED`/`CLOSED`, or via `--human-reply "close-out"`. Always runs attended.
- `<ctl> next` dispatches `inventory` → `resolve` (premise verification, with 1 re-inventory cap via `<ctl> loop`) → `WAITING_CLOSE_OUT_APPROVAL` → `tickets` (approved ticket items) → follow-up brief (`.start.*` for approved `repo-edit` items) → branch deletion → `python3 <ctl> archive --stack <name>` (preserving any new `.start.*` brief folder).
- Present the final report (verbatim `draft` items, ticket results, brief invocation, branch deletion results, and "who owns the leftovers is yours"), release lock, and stop.
