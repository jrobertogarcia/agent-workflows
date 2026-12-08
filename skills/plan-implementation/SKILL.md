---
name: plan-implementation
description: Create a detailed implementation plan for a change, including risk-based test scenarios, and surface open questions and assumptions. Use before writing code or tests.
---

# Plan Implementation

1. **Enter Plan Mode**: Switch the session into plan mode (or the host's read-only planning equivalent) before reading anything, and stay in it until the plan is approved. If the host has no such mode, treat this run as read-only. Writing only the plan artifact file in step 5 (never repository source, config, or test files) is permitted.
2. **Ground the Plan**: Read the code you intend to change and the standards that govern it. Reuse context already gathered in this thread rather than re-reading it.
3. **Resolve Uncertainty**: Settle open questions from the codebase first. Ask only what you cannot settle yourself and where different answers would change the plan. Record the rest as explicit assumptions.
4. **Write the Plan**: Cover at minimum:
   - **Goal**: the problem being solved and what "done" looks like.
   - **Changes**: files to add or modify, grouped by module or layer, with the specific edit intended for each.
   - **Sequence**: order of work and dependencies between steps.
   - **Verification**: automated and manual checks that prove it works, with test scenarios proportional to risk: happy paths, boundary conditions, edge cases, error handling, and integration points, grouped by risk or area, with the tools and test data each needs.
   - **Out of Scope**: what this plan deliberately does not do, including what is deliberately not tested and why.
   - **Open Questions & Assumptions**: from step 3.

   Include these conditional sections when applicable; omit them or state `N/A — <reason>` when the change has no runtime, security, or rollout footprint:
   - **Design Trade-offs** (when multiple viable architectures, abstractions, or data models exist): chosen approach, rejected alternatives, and key constraints.
   - **Security & Abuse Cases** (when touching auth, permissions, untrusted input, external APIs, secrets, file paths, or command execution): trust boundaries, abuse/misuse cases, and mitigations.
   - **Migration, Rollback & Observability** (when changing persisted schemas/state, public contracts, feature flags, or production behavior): migration/compatibility steps, rollback procedure, and telemetry/metrics/alerts to verify rollout health.

   Follow project conventions.
5. **Persist, Present, and Stop**:
   - Write the plan to the path the caller gives; otherwise, when `git branch --show-current` is non-empty, write atomically (temp file in its directory, `mv -f`, creating parent directories as needed) to `~/.agent-workflows/<repo>/<branch>/plan.md`, where `<repo>` is `basename(dirname(git rev-parse --path-format=absolute --git-common-dir))` and `<branch>` is `git branch --show-current`. Overwrite on re-run and report the path written.
   - **Detached `HEAD` / pre-branch / no-file**: When no path is given and `git branch --show-current` is empty (or when the caller asks not to write a file), do not construct a broken `~/.agent-workflows/<repo>//plan.md` path or write an orphaned file; present the complete plan text in the response only and state explicitly that `plan.md` was not written because `HEAD` is detached or no branch is checked out.
   - Always present the complete plan text in the response, then stop and wait for approval without writing implementation code.

