---
name: prepare-handover
description: Summarize completed work, key decisions, and verification evidence for a reviewer. Use at the end of an implementation thread.
---

# Prepare Handover

1. **Synthesize Intent & Scope**: Consolidate the completed implementation work. Describe the core problem that was solved, the high-level architecture of the changes, and what was added or modified on this branch.
2. **Document Key Decisions & Trade-offs**: Detail the non-obvious engineering choices made during development. Explain *why* certain approaches were chosen over alternatives, noting any assumptions or constraints that influenced the design. Record each deviation from the requirement or plan, one line each, with its reason.
3. **Record Verification Evidence**: Document how the changes were validated. Provide clear evidence of correctness, including the results of automated test runs, linting checks, and manual verification scenarios. List each check not yet run or not yet passing as one line, `Not run: <check> — changes review or rollout: <yes|no>`. Carry a research finding with its confidence qualifier word for word (e.g. "stat names verified in code, only the parent scope inferred"); never restate it as a weaker or different claim.
4. **Identify Review Focus Areas**: Highlight complex modules, high-risk code paths, or specific files that the peer reviewer should inspect with extra attention.
5. **Document Rollout & Telemetry (Conditional)**: Under a `Rollout & Telemetry` heading, when the change affects runtime behavior, persisted state/schemas, feature flags, or production configuration, document rollout/migration steps, rollback path, and the telemetry/metrics/logs/alerts to monitor (linking any dashboards or alerts under `Links`). Omit or state `none` when not applicable.
6. **List Follow-ups**: Under a `Follow-ups` heading, list one line per follow-up this change leaves, `- <what> — <source: deviation, pending verification, Scope Reduction, deferred finding, or open item> — <proposed action>`, or the single line `none`. A pre-existing problem this change did not cause is not a follow-up.
7. **Collect Links**: Under a `Links` heading, list as full URLs, each with a short kind label, every ticket, spec, issue and pull request the requirement or plan names, and every artifact link (staging deploy URL, dashboard, alert) in any step report of this branch under `~/.agent-workflows/<repo>/<branch>/reports/` (including `prev/`) and in this thread.
8. **Output Handover Package**: Present a structured, evidence-backed handover in the response, and write the same handover to `~/.agent-workflows/<repo>/<branch>/handover.md`, where `<repo>` is `basename(dirname(git rev-parse --path-format=absolute --git-common-dir))` and `<branch>` is `git branch --show-current`, creating directories as needed. Stop and say so when `git branch --show-current` is empty.
   - Record the tip only when the working tree is clean; otherwise stop and say the evidence would cover uncommitted changes. Make the first line `Branch tip: <SHA>`, the full `git rev-parse HEAD` output that the verification evidence covers.
   - Overwrite on re-run and report the absolute path written.

