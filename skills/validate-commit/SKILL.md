---
name: validate-commit
description: Run formatters, linters, build, and tests to confirm code is ready to commit. Use before committing.
---

# Validate Commit

Run this workflow before committing or concluding a change. All in-scope verification checks must pass before committing.

1. **Discover Repo Checks (CI Parity)**: Inspect `.github/workflows/`, build and tooling manifests (`Makefile`, `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, pre-commit configs), and repo guidelines to identify the formatters, linters, typecheckers, builds, and test suites CI runs for the changed files. Record any unrunnable check as `Not run: <check> (<reason>)` rather than silently skipping it.
2. **Scoped Automated Fixes**: Run formatters and lint auto-fixers only on in-scope changed files. Inspect `git status` and `git diff` immediately afterward and revert any accidental out-of-scope edits.
3. **Run Verification Checks**: Run the discovered lint, typecheck, build, and test commands after any auto-fix edits.
4. **Resolution & Evidence Report**: Fix all in-scope failures and re-run until green. Report pre-existing unrelated failures without modifying unrelated code, noting how they were confirmed unrelated. Report every check with its exact command, exit code, and result (`pass`, `fail`, or `not run`). Require all in-scope checks to pass before committing.
