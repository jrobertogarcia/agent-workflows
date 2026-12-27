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
- **`register <PR>`** (before `LAYERS`, no `RELEASED` layer): verify `gh pr view <PR> --json state,title,headRefName,baseRefName` is `OPEN` on `<trunk>` with a local branch (else halt). Insert as layer 0 (`RELEASED`, `scope: "registered"`, `pr: <PR>`) and renumber remaining layers via `python3 <ctl> stack update --stack <name> --layers-json '<json>'`, append the PR title to `requirements.md`, log to stack `roadblocks.md`, then continue with `python3 <ctl> next --stack <name>`.
- **Restack**: when releasing a layer with open upper layers, `<ctl> next` runs `python3 <ctl> restack run` (snapshotting refs, rebasing upper layers bottom-up, verifying `HEAD == approved_sha` and ordered `git patch-id` parity), then dispatches `upper-check` for each moved upper layer (concurrently when the host supports parallel subagents). On failure, `<ctl> next` runs `python3 <ctl> restack rollback --stack <name>` and halts with manual finish instructions. Never use `gh stack sync` or `gh stack push` directly during review rounds.

## PR Review Comments (`address` / `reopen`)

- **`address <PR>`** and **`reopen [small:|large:] <review>`** always run attended. For a located stack, pass them via `--human-reply` to `python3 <ctl> next --stack <name>`.
- **Repo and worktree for `address <PR>`**, before Locate. `<PR>` is a number or URL; pass the number to `<ctl>`.
  1. Find the repo as for a new run (`<boot>`); a bare number outside a repo with no other evidence is unclear, so ask. Read `headRefName` with `gh pr view`, `git fetch origin <headRefName>`, and locate with `--branch <headRefName>`.
  2. Get a worktree on that branch, first match wins:
     - The main checkout has it: a located run without `worktree.txt` already lives there and continues there; otherwise stop and ask the human to switch it away, because git refuses a second checkout.
     - A linked worktree already has it.
     - A located run's own linked worktree, when clean: switch it to the branch.
     - Else `git worktree add <path> <headRefName>` under `.claude/worktrees/`, with `<boot>`'s naming and ignore step. When no local branch exists, use `git worktree add --track -b <headRefName> <path> origin/<headRefName>`.
  3. Fast-forward it if it is clean and behind.
  4. Once `S/stacks/<name>/` exists, write `worktree.txt` (`created` or `reused`) unless it records a worktree that still exists.
- **Bootstrap (`NOT_FOUND` `address <PR>`)**: `<ctl> next` only handles `address <PR>` once the stack and layer exist. Before calling `<ctl> next`:
  1. Verify `gh pr view <PR> --json state,title,body,headRefName,baseRefName,headRefOid` is `OPEN`, `<worktree>` is on `headRefName`, clean tree, `git fetch origin`, and `HEAD == headRefOid` (else halt).
  2. Detect `<trunk>` and layers (if `gh stack view --json` lists the branch, keep its `OPEN` layers bottom-first; else current branch only), verifying the base chain and local branches exist; derive slug `<name>` (halt if `S/stacks/<name>/` or any `S/<b>/` exists).
  3. Write `S/stacks/<name>/requirements.md` (`address <PR>` + PR title/body) and run `python3 <ctl> stack init --stack <name> --trunk <trunk> --git-common-dir <common> --phase LAYERS --layers-json '<json>'`.
  4. Compute `<base_sha>` (`git merge-base origin/<baseRefName> HEAD`), write synthesized `S/<branch>/plan.md` (`## Goal`, `## Changes`, `## Out of Scope`), run `python3 <ctl> state init --branch <branch> --repo <repo> --target <baseRefName> --base-sha <base_sha> --tip-sha <HEAD> --phase RELEASED --pass verify` and `python3 <ctl> state transition --branch <branch> --to RELEASED --gate-1 true --gate-2 true --approved-sha <HEAD>`, log `address <PR>: bootstrapped` to stack `roadblocks.md`, then hand off to `python3 <ctl> next --stack <name> --human-reply "address <PR>"`. (Run step 4 alone if a located layer lacks `state.json`.)
- `<ctl> next` verifies clean tree and remote sync, fetches unresolved threads via `python3 <ctl> comments fetch`, triages comments with `resolve` (judging `Tier: small` against `plan.md`'s `Goal` and `Out of Scope` with no rigid file-list locking), skips trunk rebase during review rounds (`--skip-base-check`), and dispatches `replies` to write `S/<branch>/replies.md`.
- In `RELEASED`, when `replies.md` exists, report its path and "post these now; the commits they describe are pushed". Never post replies yourself.

## Close-out (`close-out`)

- Entered automatically when Reconcile sees all layers `RELEASED` and `MERGED`/`CLOSED`, or via `--human-reply "close-out"`. Always runs attended.
- `<ctl> next` dispatches `inventory` → `resolve` (premise verification, with 1 re-inventory cap via `<ctl> loop`; writes the human's page, `S/stacks/<name>/close-out.md`) → `WAITING_CLOSE_OUT_APPROVAL` → `tickets` (when `approve C<n>...` names items) → archive (also directly on `skip`, preserving any `.start.*` brief folder; also callable via `python3 <ctl> archive --stack <name>`). Bare `approve` accepts every `draft` and `repo-edit` and writes nothing; it archives only when no other item except `leave` remains, else asks again with `remaining_items`. Follow-up `.start.*` briefs for approved `repo-edit` items and local/remote branch deletions are orchestrator/manual actions outside `<ctl> next`. To delete a branch the run's own linked worktree has checked out, first run `git switch --detach origin/<trunk>` there; never switch the main checkout to free a branch, report that branch as skipped.
- **Worktree offer**: once the run is archived, read `<archive_dir>/stack/worktree.txt` (`archive_dir` is in the `DONE` payload). If it says `created` and the path exists, end the final report by offering to remove it: the path, the ignored files that would go with it (`git status --short --ignored`), and the exact `git -C <main checkout> worktree remove <path>` command. Say nothing for `reused` or an absent record.
  - An explicit yes in this thread skips Boot. Remove per `<boot>` Repository & Worktree step 5; the commit check is an empty `git rev-list HEAD --not --branches --remotes`. Any other reply removes nothing.
- Present the final report (verbatim `draft` items, ticket results, any follow-up brief or branch-cleanup results, and "who owns the leftovers is yours"), release lock, and stop.
