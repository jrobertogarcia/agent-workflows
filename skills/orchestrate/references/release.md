# Orchestrate: Release Text

Extends `SKILL.md`.

## Draft

Run when `AUDITING` leaves for Gate 2 (`B` `APPROVE`, or per `<review-fix>`), and from Gate 2 or Release when `S/<branch>/pr-draft.md` is missing or its `Branch tip:` differs from `approved_sha`.

- Dispatch `draft`. Transient if `pr-draft.md` lacks line 1 `Branch tip: <approved_sha>`, line 2 `Missing links: …`, line 3 `Title: …`, blank line, and non-empty body.
- Attended runs leave body shape to `draft` and Gate 2; when `unattended` is set, run **Draft check** below before transitioning to `WAITING_RELEASE_APPROVAL`. (`retry` after a `draft` BLOCKED re-runs `draft`.)

### Draft check (unattended)

Run mechanical linting via:
```bash
python3 <ctl> draft lint --draft-file S/<branch>/pr-draft.md --approved-sha <approved_sha> --handover-path S/<branch>/handover.md [--template-path <path>] [--parent-pr-url <url>] --base-sha <base_sha> --tip-sha <HEAD>
```
Checks headings, process vocabulary, line/bullet bounds, and handover/parent links. On `FAIL`, dispatch `draft` once as `redraft` with the failed checks verbatim (not counted) and re-run `<ctl> draft lint`. A second `FAIL` appends failures to `roadblocks.md` and stops at Gate 2 as attended (nothing auto-approved, no PR opened).

## Gate 2

- **Unattended** (`<boot>`): if `<ctl> draft lint` passed and `<resolve>` stop conditions do not apply, record auto-answer, set `--gate-2 true`, and run Release without presenting; else present as attended.
- **Presentation**: show `pr-draft.md` title and body verbatim, plus `Missing links` if not `"none"`. If `comments.md` exists, also show `git log --oneline --cherry-pick --right-only origin/<branch>...HEAD --not <base_sha>`, run Replies per `<comments>`, and show `replies.md` verbatim (`fix <n>` selects review findings; adjust replies via `fix small:`/`fix large:`).
- **Re-presentation**: first presentation in a thread or after compaction is complete. Later ones always show `pr-draft.md` title/body verbatim (and `Missing links` if not `"none"`), plus only changed parts (`git log --oneline <last HEAD>..HEAD` if `HEAD` moved, findings per `<resolve>`, `handover.md` if rewritten, `replies.md` if rewritten), naming unchanged paths.
- **`redraft <feedback>`** (when `HEAD == approved_sha`; else handle moved `HEAD`): set `--gate-2 false`, dispatch `draft` with feedback + current `pr-draft.md`, and re-present Gate 2 (uncounted, recorded in `decisions.md`).

## Release

Requires `gate_2_release_approved` true, `HEAD == approved_sha` (else enter `IMPLEMENTING`, uncounted), and `pr-draft.md` `Branch tip: == approved_sha` (else clear `--gate-2 false`, run Draft, present Gate 2—never publish an unapproved draft).

1. **Restack** (if open layers sit above this branch): per `<comments>`, capturing lease SHAs and upper PR numbers.
2. **Deterministic release**: run directly (no `release` subagent):
   ```bash
   python3 <ctl> release run --branch <branch> --target <target> --approved-sha <approved_sha> --draft-file S/<branch>/pr-draft.md --stack <name> [--unattended|--attended] [--target-is-layer] [--leases-json '<json>'] [--upper-prs-json '<json>'] [--unmerged-pr <n>...] [--parent-pr <n>] [--skip-text-check]
   ```
   `<ctl> release run` enforces `--draft` **before** calling `gh pr create` whenever unattended, checks `git cherry` against `origin/<branch>`, performs single-branch or atomic multi-layer push, opens or edits the PR (pass `--skip-text-check` when `roadblocks.md` logs a `PUSHED` at `approved_sha` with no later `reopen:`), runs `gh stack link` when stacked, and verifies live `OPEN` state, `baseRefName`, `headRefOid`, `isDraft` (when unattended), and stack membership.
3. **Handle response**:
   - `OK` or `ALREADY_MERGED`: transition `state.json` to `RELEASED`, update the layer's `pr` and `RELEASED` status in `stack.json`, and advance `active_layer_index` to the next `PENDING` layer if any (if advanced, re-run Reconcile and continue at Branch creation).
   - `PUSHED`: log `PUSHED` with `approved_sha` to `roadblocks.md`, report the approved title and body for the human to open the PR against `<target>`, and stop (flag stays true; next invocation resumes here).
   - `HALT`: append the cause to `roadblocks.md`, leave phase and `gate_2_release_approved` unchanged (do not set `BLOCKED`), report the error, and stop; next invocation resumes Release once fixed.
