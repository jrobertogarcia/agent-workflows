---
name: create-branch
description: Check out the latest default branch and create a new feature branch using Conventional Commits. Use when starting new work.
---

# Create Feature Branch

1. **Check Workspace & Base**: Check `git status` for uncommitted changes—stop and confirm before switching or stashing if the tree is dirty. Identify the base branch (the caller's base for stacked work, else detect the default branch via `origin/HEAD`, falling back to `main` or `master`) and fetch the latest `origin/<base>`. Never assume `<default-branch>` can be checked out; in a linked worktree where another worktree holds `<default-branch>`, branch directly from `origin/<default-branch>`.
2. **Validate Branch Name**: Derive a Conventional Commits branch name (`feat/<slug>`, `fix/<slug>`, `chore/<slug>`, `refactor/<slug>`, `docs/<slug>`, `test/<slug>`) matching repository conventions and avoiding personal/username prefixes or auto-generated names. Verify the branch name does not already exist locally or on `origin`; if it does, stop and ask whether to switch to it or pick a new name.
3. **Create & Confirm**: Create and switch to the new branch from the updated base ref, verify `git branch --show-current` matches `<branch-name>`, and report the base commit SHA.
