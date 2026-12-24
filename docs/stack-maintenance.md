# Stack Maintenance After Release

Once stacked layers are open as pull requests, addressing review comments, rebasing, and merging are manual and yours. Do this only while `orchestrate` is not acting on the stack: no layer is active, or the run is waiting at a gate or `BLOCKED`.

* **Using `orchestrate reopen`**: For a review on any open layer with no layer active, you can instead reply `reopen` with the review (optionally tagged `small:` or `large:`). `orchestrate` first checks for commits others pushed and requires the layers below to match `origin`, then runs that layer back through the lifecycle and refreshes its pull request text at Release approval. At release it restacks the layers above, validates each that moved, and pushes them atomically; if any of that fails, finish by hand with steps 4–5 below and invoke `orchestrate` again.
* **Text-only changes**: For a review asking only for a change to the PR title or body, reply `redraft` at Release approval.
* **External edits**: Any move of the layer `orchestrate` is working on made outside one of its steps (an edit, or a rebase while waiting at a gate) makes its next run halt until you reply `adopt`, which re-validates and re-reviews the branch.

---

## One-Time Setup & Worktree Rules

Once per clone, enable `rerere`:

```bash
git config rerere.enabled true
```

* A layer checked out in a linked worktree can be edited only in that worktree.
* `gh stack rebase --upstack` refuses while the worktree of any affected layer is dirty.

---

## Addressing a Review Comment on Any Released Layer

1. **Sync**: Run `gh stack checkout`, then `git fetch origin`. For each unmerged layer `<b>` that exists on `origin`, this must print nothing:
   ```bash
   git log --oneline --cherry-pick --right-only <b>...origin/<b> --not origin/<trunk>
   ```
   A listed commit is safe to ignore only if it is your own pre-rebase version of a commit: it is reachable from an entry of `git rev-list -g <b>` and its author and subject match one of your rewritten commits, or, after a merge, it is one of the merged layer's commits or GitHub's rewrite of one (`gh pr view <pr> --json commits` lists them). Otherwise someone else pushed it: stop and integrate it (for example `git cherry-pick <sha>` onto your local `<b>`), then run the check again.
   Then, from the bottom layer, run `gh stack rebase --upstack`. Do not use `gh stack sync` or `gh stack push` anywhere in maintenance: both force-push with leases from their own fetch, and `push` is not atomic.

2. **Check the parent**: On the layer to edit, confirm the parent is an ancestor; otherwise stop:
   ```bash
   git merge-base --is-ancestor <parent> HEAD
   ```

3. **Edit**: Make the changes on the layer, then run `validate-commit` and `create-commit`.

4. **Restack**: From the edited layer, run `gh stack rebase --upstack`, then run `validate-commit` on each branch above it.

5. **Push**: `gh stack rebase` fetches unless given `--no-trunk`, so run `git fetch origin` and the step 1 check again. After integrating any listed commit as step 1 says, repeat from step 4 (restack the layers above and re-validate) before recording leases. Record `git rev-parse origin/<b>` for each unmerged layer that exists on `origin`, then, with no fetch in between, push all of them in one atomic push leasing each ref on its recorded SHA:
   ```bash
   git push --atomic origin \
     --force-with-lease=refs/heads/<b1>:<sha1> --force-with-lease=refs/heads/<b2>:<sha2> \
     refs/heads/<b1>:refs/heads/<b1> refs/heads/<b2>:refs/heads/<b2>
   ```
   Afterwards `git ls-remote origin` must show each layer at its local tip. A rejection pushes nothing; retry from the fetch.

6. **Merge**: Merge the bottom layer with:
   ```bash
   gh stack merge <pr> --squash|--rebase|--merge --yes
   ```
   A bare number is tried first as a stack number, then as a PR number, and `--yes` skips confirmation, so first confirm `<pr>` is not in the stack numbers listed by `gh api --paginate repos/<owner>/<repo>/stacks --jq '.[].number'`. Plain `gh pr merge` is refused for stacked pull requests.

7. **Verify after a merge**: Run `git fetch origin`. GitHub retargets the next pull request to trunk and rewrites the branches above, so the next maintenance starts at step 1.
   * Record `git rev-parse <b>` for each remaining layer as its old tip.
   * On the lowest remaining layer `<b>`, `git log origin/<trunk>..<b>` must list only its own commits. Otherwise run `git rebase --onto origin/<trunk> <headRefOid> <b>`, taking the merged PR's `headRefOid` from `gh pr view <pr> --json headRefOid` (it is the exact tip GitHub merged, independent of your local branch).
   * From that layer, run `gh stack rebase --upstack`; if `gh-stack` refuses, rebase each layer above in order with `git rebase --onto <parent> <parent's old tip> <b>`.
   * On each layer above, `git log <parent>..<b>` must list only that layer's own commits.
   * Push as in step 5.

When a pull request merges, `orchestrate` keeps that layer's state until close-out, which runs once every layer has merged or closed; maintenance never writes it.
