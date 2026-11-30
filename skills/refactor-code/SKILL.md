---
name: refactor-code
description: Audit structural design problems and apply the behavior-preserving restructure after approval. Use when code needs restructuring rather than subtraction.
---

# Refactor Code

## Design Principles
- **SOLID**: Single responsibility, extension points, decoupled layers.
- **Coupling & Cohesion**: High internal cohesion, low external coupling.
- **Readability**: Self-documenting naming, clean control flows.

## Execution
1. **Audit & Plan**: Switch the session into plan mode (or the host's read-only planning equivalent) before reading anything, and stay in it through the audit. If the host has no such mode, treat the audit as read-only. Inspect the target scope, assess existing test coverage (flagging untested paths that need characterization tests or carry regression risk), cite concrete structural smells with file and line references, and present a minimal behavior-preserving plan stating the invariants and public contracts that must not change and what is out of scope. **Wait for user approval before modifying code**, then leave plan mode before applying any restructure.
2. **Baseline & Incremental Refactor**: Verify the relevant build and test baseline passes before modifying code (or explicitly record pre-existing failures). Apply small, behavior-preserving restructures incrementally to the approved scope; keep behavior invariant and do not mix in new features or unrelated bug fixes (note discovered bugs separately).
3. **Verify**: Re-run build, lint, and test commands after refactoring, confirm `git diff` stays within the approved refactor scope, and report the exact commands and outcomes proving no behavioral regressions.
