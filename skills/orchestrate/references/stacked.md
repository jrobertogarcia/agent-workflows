# Orchestrate: Stacked Work

Read when `stack.json` has more than one layer, or on `register`. Extends `SKILL.md`.

## Boot

- **Closed layer** (Reconcile in `<boot>`, a `CLOSED` layer with a non-`MERGED`/non-`CLOSED` layer above it): halt, "<PR URL> was closed; reopen it to continue the stack.", keeping its folder for close-out until nothing above depends on it or the human replies `abandon`.
- **Merged target** (after Reconcile in `<boot>`): if the `ACTIVE` layer's `<target>` reads `MERGED`, run Fresh trunk below and update `state.json` `target_branch` to `<trunk>`; drift check 4 then rebases it.
- **Upstack rebase** (drift check 4 `NEEDS_REBASE` when `<target>` is a layer): run `python3 <ctl> restack run --trunk <trunk> --layer <branch> [--layer <upper>...] --base-layer <branch> --stack <name>` (add `--squash-merged-onto-trunk` if a lower layer squash-merged onto trunk). `<ctl> restack run` snapshots refs automatically before rebasing; on `HALT` (conflict or mismatch), run `python3 <ctl> restack rollback --stack <name>` if refs moved and set `BLOCKED` naming the conflicting files and manual rebase command (`gh stack rebase --upstack <branch> --no-trunk`) with "do not push this branch, then reply `adopt`".

## Phases

- **Split approval** (`WAITING_SPLIT_APPROVAL`): present each layer's branch and scope and stop: `narrow` per below; any other reply besides `approve` is discussion (record in `decisions.md`, answer, and re-present changed layers; first presentation in a thread or after compaction is complete). `approve` continues only after checking:
  - `gh stack --version` >= 0.2.1 and `git --version` >= 2.36 (else halt naming versions and upgrade commands);
  - `gh api --include 'repos/{owner}/{repo}/stacks'` first line status 200 (else halt noting github.com / auth requirements).
  Unattended (`<boot>`): auto-approve once checks pass; a failing check halts. Either halt offers `narrow <requirement>`: append the narrowed requirement and "Exactly one layer." to `requirements.md`, keep only `RELEASED` layers, set `STACK_DECOMPOSITION`, and re-run `decompose` (halt if it still returns >1 layer).
- **`register <PR>`** (before `LAYERS`, no `RELEASED` layer): `gh pr view <PR> --json state,title,headRefName,baseRefName` must be `OPEN` on `<trunk>` with a local branch, else halt. Insert as layer 0 (`RELEASED`, `scope`: `"registered"`), renumber others, append title to `requirements.md`, log to stack `roadblocks.md`.
- **Parent** (Branch creation in `<start>`): highest `RELEASED` layer reading `OPEN`.
- **On a parent** (Branch creation in `<start>`): run `python3 <ctl> branch create --branch <branch> --trunk <trunk> --parent <parent> --stacked --open-layer <b1> [--open-layer <b2>...] [--has-merged-lower]`. `<ctl> branch create` verifies current branch, checks cherry-pick and remote sync for open layers, runs lower-layer rebase when `--has-merged-lower` is set, ensures `gh-stack` tracking, and creates/verifies `<branch>`. Halt on `HALT`. `<target>` is `<parent>`.
- **Fresh trunk**: run `python3 <ctl> branch fresh-trunk --trunk <trunk>` (fetches `origin/<trunk>`, fast-forwards local `<trunk>` when no worktree has it checked out, and tolerates another worktree having local `<trunk>` behind `origin/<trunk>`). Halt on `HALT`.

## Release

- **Link & Stack membership**: handled deterministically by `python3 <ctl> release run` (per `<release>`), which runs `gh stack link --base <trunk> <unmerged PRs>` and verifies `repos/{owner}/{repo}/stacks?pull_request=<number>` lists the PR and its parent PR.
