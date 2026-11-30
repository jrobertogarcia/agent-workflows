---
name: root-cause
description: Investigate an issue to identify its root cause with evidence before proposing fixes. Use when debugging.
---

# Root Cause Analysis

Investigate objectively to identify the definitive trigger of an issue using evidence-based reasoning. Do not propose or apply fixes until the root cause is confirmed by evidence.

1. **Reproduce & Scope**: Record the observed symptom, expected behavior, and exact reproduction steps or failing signal (test, error, log). If the issue is not reproducible locally, state what evidence is present and what is missing.
2. **Form & Falsify Hypotheses**: Enumerate competing plausible hypotheses (including recent changes or history when relevant) and actively test and falsify them against code paths, logs, or runtime state rather than stopping at the first plausible explanation.
3. **Trace the Causal Chain**: Trace end-to-end from trigger to failure with concrete file/line, log, or state citations, separating the underlying root cause from contributing factors and downstream symptoms.
4. **Report & Gate**: Present the **Definitive Root Cause** and the **Evidence Chain**—explicitly distinguishing verified observations from inferences, and listing ruled-out hypotheses and remaining unknowns. Stay read-only and wait for user approval before proposing or applying fixes. Create a file only when requested.
