---
name: phase-breakdown
description: Divide a large change into small, independently verifiable phases. Use before planning implementation of a complex task.
---

# Phase Breakdown

Analyze and systematically divide a complex implementation into logical, independent, and incrementally testable phases. Reuse context already gathered in this thread rather than re-reading it. **Enter Plan Mode**: Switch the session into plan mode (or the host's read-only planning equivalent) before reading anything, and stay in it until the breakdown is approved. If the host has no such mode, treat this run as read-only.

## Principles
* **Atomicity**: Each phase must be logically complete and independently verifiable.
* **Risk-First**: Prioritize high-uncertainty, architectural, or foundational components early.
* **Green Trunk / Shippable Increments**: Every phase leaves the build and tests passing with no broken intermediate state.
* **Feedback Loops**: Keep changes small to establish fast, reliable feedback loops.

## Output Structure
For each phase, specify:
* **Goal**: the outcome this phase delivers.
* **Depends on**: prior phases or prerequisites (or `none`).
* **Deliverables & Affected Areas**: concrete components, modules, or artifacts changed.
* **Verification Gate**: how stability and correctness are proven before starting the next phase.
* **Deferred / Out of Scope**: what this phase deliberately leaves to later phases or excludes.

Follow the phase list with:
* **Sequencing Rationale & Risks**: why the order is risk-first, plus any rollout or compatibility boundaries between phases.
* **Open Questions & Assumptions**: unresolved questions or assumptions that could shift phase boundaries.

## Outcome
* **Phase-Only**: Focus exclusively on proposing the execution sequence. Do not write source code or draft file-level implementation plans. Create a file only when requested.
