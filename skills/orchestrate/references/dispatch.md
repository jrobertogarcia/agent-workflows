# Orchestrate: Dispatch

Read before the first dispatch in a phase and after any context summary. Extends `SKILL.md`.

## Dispatch

Send every LLM step as one prompt (built from the template) to a fresh `orchestrate-step` subagent (no conversation history, never a fork, working in `<worktree>`). `branch` and `release` are not subagents—run them directly via `<ctl> branch` and `<ctl> release`.

- **Concurrency**: run one step at a time and change nothing until its final report arrives, **except** two safe parallel pairings when the host supports parallel subagents:
  1. Unattended Start: `story` and `context` (on `requirements.md` alone) concurrently, waiting for both before `resolve` / `STACK_DECOMPOSITION`.
  2. Restack verification: `upper-check` across multiple moved upper layers concurrently, each in its own detached temporary worktree.
  Keep `A2` strictly sequential before `B`.
- **Unattended budget guard**: before every subagent dispatch in an unattended run, run `python3 <ctl> budget check --stack <name> [--branch <branch>]`; on `BUDGET_EXCEEDED`, set `BLOCKED` (or Stack `blocked`) and stop. Record each launch with `python3 <ctl> budget increment --stack <name> [--branch <branch>]`.
- **Before every step**: `git status --porcelain --untracked-files=all` must be empty, else halt listing dirty paths.
- **Committing steps (✎)**: after return, read `git rev-parse HEAD` yourself and update `branch_tip_sha` via `<ctl> state transition` (folded into the `BLOCKED` transition if it blocks).
- **After every step**: `git branch --show-current` unchanged, tree clean, `HEAD == branch_tip_sha` for unmarked steps, and `branch_tip_sha` is an ancestor of `HEAD` for ✎ steps; else halt with the report.
- **Result**: the reply's last line `Result: <token>` must match a step Token or `STOPPED` verbatim. Missing/unrecognized token, crash, or network/rate-limit error is transient: retry once unchanged (not counted); a second transient sets `BLOCKED` (except `resolve`, per `<resolve>`). `STOPPED` sets `BLOCKED` (except `resolve`). If a worker may still be running (timeout/disconnect), halt without re-running.
- If the host cannot dispatch a fresh `orchestrate-step` subagent, halt: 'orchestrate needs a host that can run the `orchestrate-step` agent as a subagent; install it with `setup.py link`.'

Template (omit branch clause before the branch exists or for close-out steps; `<guidelines>` is `AGENTS.md` else `CLAUDE.md` else omit; `<skill reference>` uses Paths; for `A1` use "the approved plan at `<plan.md path>`, committing per `<create-commit>`"; for `A2` use "`<validate-commit>`, then `<prepare-handover>` for the handover"):

```
Work only in <worktree>, on branch <branch>.
Step <step_id>: follow <skill reference>.
Repo guidelines: <guidelines>.
Inputs:
<labeled absolute paths and short values; never report text>
Instructions:
<step instructions from table>
Follow your orchestrate-step agent rules.
Report to <report path>. Your reply is only `Report: <report path>`, `Summary: <one line: the outcome, or a failure's root cause>`, the lines these instructions ask for, and last `Result: <one of TOKENS>`, or `Result: STOPPED` if you stopped.
```

| Step | Skill | ✎ | Inputs | Instructions | Tokens |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `story` | `review-story` | | `requirements.md`; on re-run, stack `resolve.md` if any | Number clarifying questions. Second-to-last line: `Open items: <n>`. | `READY` |
| `context` | `gather-context` | | `requirements.md`, stack `resolve.md` if any | Target what the requirement names; if ambiguous, choose and list what you skipped. Write `<context.md path>` atomically (`tmp` + `mv -f`); report what you wrote. | `READY` |
| `decompose` | `phase-breakdown` | | `requirements.md`, `context.md` if any, stack `resolve.md` if any | Split into layers, bottom first (~400 changed lines/layer; 1 layer if it fits). Per layer: `Branch: <Conventional Commits name>` then `Scope: <deliverables, verification, and what other layers own>`. Second-to-last line: `Layers: <n>`. | `READY` |
| `plan` | `plan-implementation` | | `requirements.md`, `context.md` if any, stack `resolve.md` if any; on `PLANNING` re-dispatch, branch `resolve.md`; on re-plan, prior `plan.md` + `plan-feedback.md`; `git log --oneline <base_sha>..HEAD` if non-empty; all layer branches/scopes if >1 layer (marking this one) | Read-only except atomic write to `<plan.md path>` and report. On re-plan, read prior `plan.md` first. Plan only the marked layer's scope. Note existing commits to keep/revert. Number Open Questions & Assumptions; second-to-last line: `Open items: <n>`. With branch `resolve.md`, adopt Settled answers and assume Needs you recommended options. Carry research qualifiers verbatim. | `READY` |
| `resolve` | `resolve-open-items` | | item kind, source file (report or `comments.md`), `requirements.md`, `context.md` if any, `plan.md`; on story re-run, stack `resolve.md` | Report full per-item findings plus Settled and Needs you lists. Triage: closing lines `Item <n>: <fix\|defer\|discuss\|already answered> Tier: <small\|large> <settled\|needs-you>`. `PLANNING`: second-to-last line `Plan changes: <n>`. Return `NEEDS-DECISION` when Needs you is non-empty. | `SETTLED`, `NEEDS-DECISION` |
| `A1` | plan + `create-commit` | ✎ | `plan.md`, `requirements.md`, stack `resolve.md` if any, branch `resolve.md` if any (include `<resolve>` override sentence); on fix pass, `fix-input.md` (and `comments.md` if present) | Execute `plan.md` within scope, skipping committed work. On a fix pass (`A1-fix`/`A1f`), address `fix-input.md` (if `Selected:` is present, only selected items + `## <step id>` sections are in scope; `## Source` is context) and finish any remaining `plan.md` work. If a fix needs work outside `plan.md`'s Goal/Changes/listed files or touches Out of Scope, commit nothing and stop—**except** pure comment/non-instruction-doc/whitespace edits, or when `comments.md` exists and an approved review comment directly requires adding a test or helper file (still respecting Out of Scope). Run **fast targeted checks** for changed files before each commit (do not repeat the full repo test suite here). On initial `A1` (not fix pass): after the last commit, audit `git diff <base_sha>...HEAD` per `<refactor-code>` and apply behavior-preserving restructures only to changed files (never Out of Scope), then audit per `<simplify-diff>` and apply only Safe Cuts and Simplifications within plan scope; re-run targeted checks and commit each pass separately. List out-of-scope restructures or Scope Reductions under `## Out of scope`. | `DONE` |
| `A2` | `validate-commit`, then `prepare-handover` | ✎ | `plan.md`, `requirements.md`, current round's `A1`/`A1-fix`/`A1f` report(s) only | Run **full independent verification** (discovering repo CI checks) once and commit any fixes per `<create-commit>`. Return `FAIL-UNRELATED` only when each remaining failure reproduces at `<base_sha>` in `git worktree add --detach "$(mktemp -d)" <base_sha>` (removed with `git worktree remove --force`); if a failing check cannot be checked there, list it under `Not run:` and return `FAIL-UNRELATED` (in unattended mode, any unverified `Not run:` failure sets `BLOCKED`). `PASS` when repo defines no checks. List `FAIL-UNRELATED` failures under `## Out of scope`. Unless `FAIL-IN-SCOPE`, write `<handover.md path>` with your verification evidence, `Not run:` items, artifact links from current-round A1 reports, and verbatim research qualifiers. | `PASS`, `FAIL-IN-SCOPE`, `FAIL-UNRELATED` |
| `B` | `review-branch` | | `plan.md`, `requirements.md`, branch `resolve.md` if any; layer scopes if >1 layer; on fix diff, `fix-input.md` + `review.md` if any | Target `<target>`; diff `git diff <base_sha>...HEAD` (or fix diff per `<review-fix>`). Check against `requirements.md` (marked layer scope), `plan.md` (including `## Small fix` in `resolve.md`), and repo guidelines; do not re-raise Settled items. Where plan and requirements disagree, requirements win ("requirement miss, plan gap", action `discuss`, `large`) unless Out of Scope or Settled excludes it. Use `APPROVE` or `REQUEST CHANGES`. Number findings most-severe first with action (`fix`/`defer`/`discuss`) and tier (`small` if inside plan Goal/Changes/files and not Out of Scope, or pure comments/non-instruction docs/whitespace; else `large`). Closing lines: `Finding <n>: <Critical\|Important\|Suggestion\|Nitpick> <New\|carried>` then `Item <n>: <fix\|defer\|discuss> Tier: <small\|large> <settled\|needs-you>` (`needs-you` iff `discuss`). Second-to-last line: `Open items: <n>`. | `APPROVE`, `REQUEST CHANGES` |
| `draft` | `create-pr` | | `handover.md`, `requirements.md`; parent PR URL if >1 layer; on `redraft`, current `pr-draft.md` + feedback verbatim | Base `<target>`, diff `git diff <base_sha>...HEAD`, Draft-only: yes. Run `create-pr` step 2 template command, pass `Template: <path or none>`. On redraft, revise current draft per feedback under body rules; else if an `OPEN` PR exists, update its title/body from the diff within body bounds. Write `<pr-draft.md path>`: line 1 `Branch tip: <HEAD>`, line 2 `Missing links: <kinds or none>`, line 3 `Title: <title>`, blank line, then body. | `DONE` |

## Reports

- **Paths**: `S/<branch>/reports/<file>` once `S/<branch>/` exists; else `S/stacks/<name>/reports/<file>` (or `<provisional>/reports/<file>` during Start). File name: `<step_id>.md` (`resolve-<purpose>.md` for `resolve`, purpose `story`, `story-rerun`, `plan`, `triage`, or `close-out`). Close-out steps are defined in `<close-out>`.
- **Before dispatch**: `mkdir -p` reports dir and `<reports>/prev/`, move any existing report for that step to `<reports>/prev/<stem>-<UTC>.md` (preserving `## Out of scope` for close-out). For `context`, `rm -f context.md`.
- **Transient**: missing report file; missing `context.md` after `context`; missing or stale `plan.md` (`! -nt` `state.json` and inputs) after `plan`.
- **Fix Input**: write atomically (`{ ...; } > "$tmp" && mv -f "$tmp" <dest>`):
  - step report: that report file;
  - **selection block** (auto-fix, `fix <n>, <m>`): `Selected: findings <n>, <m>` (or `comments`), then `## Source <path>`, then frozen copy of `review.md` or `comments.md`;
  - **Small from text**: the human's text;
  - **inner pass** (`A2f` `FAIL-IN-SCOPE`): keep the round's original selection/goal block and **replace** any prior `## A2f` inner-pass section with only the latest failing `A2f` report (never recursively embed prior `fix-input.md` bodies).
- **Item lookups**: use `grep`, never full file reads: `grep -m1 -E '^Finding <n>: (Critical|Important|Suggestion|Nitpick) (New|carried)$'` (first match) and `grep -E '^Item <n>: (fix|defer|discuss|already answered) Tier: '` (last match).
