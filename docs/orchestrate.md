# Orchestrate Guide

`orchestrate` drives one requirement end to end using a complexity-routed lifecycle managed by `ctl.py next`, which owns transition routing, worker-output validation, deterministic post-implementation checks, budget accounting, and step-prompt assembly.

## How It Works

### Default vs. Stacked Path

* **Default 1-PR fast path**: Starts with pre-branch `plan` (grounding directly in the codebase and resolving codebase-answerable questions inline) and creates the branch after plan approval.
* **Escalated stacked path**: When `plan` flags multi-PR scope or high ambiguity—or when you opt in with `stacked` or `full`—it escalates to `story` and/or `decompose` and builds a stack of branches with `gh-stack`, one pull request per layer, bottom first.

### Fresh-Context Subagents & Layer Flow

Each LLM step goes to a fresh general-purpose subagent (on Opus on Claude Code) with no conversation history, so every step—including `review-branch`—starts with a clean context.

After plan approval, each layer runs:
1. **`A1` (Implement & Verify)**: Implements within `plan.md`'s `Goal` and `Out of Scope`, refactors and simplifies its own diff, runs full repository checks/tests, commits, and writes `handover.md`.
2. **Deterministic `ctl.py next` check**: Verifies clean tree, commit ancestry, and recorded handover/verification evidence.
3. **`B` (Fresh-Thread Review)**: Runs `review-branch` static diff review plus optional read-only targeted verification commands, giving each finding a recommended action and tier.

The orchestrator only coordinates and keeps its state under `~/.agent-workflows/<repo>/`; it never edits code. Workers write their full reports and plans to that folder and return a short summary with the report's path. The orchestrator's thread holds paths and summaries, opening a report only to show it to you.

---

## Starting a Run

Start with a prompt like the template below, or with free text, a file, or a link; every label is optional and the whole message is taken as the requirement. When installed as a Claude Code plugin, the command is `/agent-workflows:orchestrate`.

```text
/orchestrate
Requirement: <what to build or fix; a ticket key such as ID-123 helps>
Sources: <links, files, or issues to read>
Constraints: <scope limits, standards, things not to touch>
Stack name: <optional; default is the ticket key or a slug of the title>
```

* **Any folder**: Start from any folder, such as one that holds all your repositories. `orchestrate` works out the repository from the requirement, its links or ticket, and your local clones, and says which one it chose and why. It asks when that is unclear or the work spans several repositories, even in an unattended run, and stops when the repository is not cloned.
* **Fresh code**: Before planning, it fetches the remote default branch and creates a worktree at that commit under the repository's `.claude/worktrees/`. If you start in a linked worktree of that repository with no changes or commits of its own, it updates and uses that one. If the fetch fails, it stops.
* **Main checkout**: Its files, branch, and uncommitted work never change. If `.claude/worktrees/` is not ignored, `orchestrate` adds it to the clone's local `.git/info/exclude`.
* Add `stacked` or `full` to opt into the escalated path directly.
* To run without pausing at routine approvals, start with `/orchestrate unattended` instead (see [Unattended Mode](#unattended-mode)).

---

## Human Gates & Commands

Where the host has a structured question tool, gates show their verbs as buttons. Picking one that takes text or numbers (`fix`, `redraft`, `narrow`, `re-plan`) is followed by a typed turn for the text or numbers, and plan feedback is always typed in chat. Typing the verb always works.

| Touchpoint / State | What You Review | Available Replies / Verbs |
| :--- | :--- | :--- |
| **Story review** | Settled list and Needs you questions. Stack name defaults to the ticket key or a title slug (asked only if taken). | Override any Settled item, answer Needs you questions, or reply with a different stack name. Unanswered items proceed on their recommended option. |
| **Plan approval** (each layer) | Short summary (scope, risks, open questions), link to `plan.md`, and Settled / Needs you lists. No code is written before approval. | `approve` (accepts each Needs you item's recommended option), or give feedback for a revised plan. |
| **Release approval** (each layer) | Diff summary, review verdict, numbered findings (each with recommended action and tier), handover, and PR title/body. | `approve` (opens the PR), `redraft` (with feedback to change PR text only), `fix 3, 5` (fixes listed findings at the highest of their tiers), or `fix small: …` / `fix large: …` (untagged feedback is `small`). |
| **BLOCKED** | Reported cause of the halt. | `fix` (with direction; takes `small:` / `large:` once plan is approved), `re-plan` (with optional feedback), `retry` (re-run failed step unchanged), or `adopt` (accept branch as-is / clear moved-tip halt). |
| **Any time** | Active run or leftover story-review folder. | `abandon` (drops run state, keeps branches and PRs, and removes the worktree `orchestrate` created only if it holds no work) or `abandon <path>` (deletes a leftover story-review folder). |

### Release Approval Details

* **`small` vs. `large` fixes**: A `small` fix runs a short fix pass that re-validates and re-reviews only the fix, stopping if the fix needs more than the plan allows. A `large` fix triggers a revised plan and plan approval.
* **Automatic `REQUEST CHANGES` rounds**: If the verdict reads `REQUEST CHANGES`, automatic rounds fix small `Critical` and `Important` findings and stop when a round raises no new one, or when a finding needs a larger change or your call.
* **Restricted PR creation**: If the worker cannot open the PR directly, it pushes the branch and hands you the approved title and body; open the PR, then invoke `orchestrate` again.

### Handling Halts & Rebases

* **Rebase conflicts**: Run the named rebase command by hand, do not push the branch, and reply `adopt`.
* **Pre-branch halts**: Before a branch exists, reply `fix` with direction or `retry`.
* **Other halts**: Fix the cause and invoke `orchestrate` again, unless the halt names a specific reply (such as `narrow`).

---

## Unattended Mode

Start a fresh run with `/orchestrate unattended <requirement>` (any case; `$orchestrate` where the host uses `$`), or—on a host with no skill command—put a line that is just `unattended` in the first paragraph.

* **What it authorizes**: Consents to pushing branches and opening **draft** pull requests without your approval.
* **Automatic approvals**: Answers story review, split approval, Plan approval, and Release approval with their recommendations (each logged in `decisions.md` as `(auto: unattended)` and listed in the next report).
* **Findings handling**: Auto-fixes blocking (`Critical` and `Important`) findings recommended as small fixes, and surfaces non-blocking `Suggestion` and `Nitpick` findings in `handover.md` and the PR draft rather than auto-fixing them.
* **When it stops**: Stops only at `BLOCKED`, a halt, a `large` or `re-plan` need, a Needs you item with no recommendation, or Release approval with an unresolved `Critical`/`Important` or `discuss` finding. Buttons appear only at these stops.
* **Scope**: Applies to fresh runs only; `address`, `reopen`, and `close-out` stay attended.
* **Ambiguous phrasing**: If the prompt has something close to unattended (such as `Unattended: yes`), the run asks once before starting: `yes` runs unattended, any other reply runs attended.
* **Pre-flight & budgets**: Checks the PR draft mechanically before Release approval and stops if it fails twice. Default budgets cap each run at **12 dispatches per layer**, **30 dispatches per run**, and **90 minutes wall-clock**.

---

## Resuming Across Threads

Invoke `orchestrate` again from any folder with the stack name, or with its provisional path until the plan or story review is done. It continues in the run's own repository and worktree and never starts a new one. In the run's worktree, on the layer's branch, you can leave the name out.

* If two repositories have a run with the same name, use `<repo>/<name>`.
* The first stop in a thread that waits for your reply ends with the resume command, and so does any stop where it changes.
* Text after that command is treated as your reply, so you can move to a new thread at any stop: the state folder holds every identifier, answer, and ruling, and the old thread holds nothing more.
* Use one thread per stack at a time.
* If a pull request is closed with a layer above it, the run halts; reopen the pull request to continue.

---

## Review Comments, Existing PRs & Close-Out

### Addressing Review Comments (`address` / `reopen`)

* **`address <PR number or URL>`** (from any folder) or **`reopen`** (on a released layer) fetches the review, triages each comment (action, `small` or `large` tier, and other instances of the same mistake), shows what each reply runs and skips, and stops.
* `address` works in a linked worktree on the pull request's branch, creating one if needed. If your main checkout has that branch, it asks you to switch it away first.
* It does not rebase onto a moved trunk; rebase by hand per [Stack Maintenance](stack-maintenance.md).
* Reply `fix 2, 4`, tagged feedback, or `adopt` when nothing needs code (`adopt` with nothing changed only drafts replies; otherwise it runs the full implementation loop).
* A small fix runs the short fix path, and Release approval lists that round's commits. Draft replies in `replies.md` are shown at Release approval; post them yourself after release.

### Registering Existing PRs (`register`)

* Before layers are approved, `register <PR number>` builds the stack on an existing open pull request.

### Close-Out (`close-out`)

Once every pull request has merged or closed, invoke `orchestrate` with `<name> close-out` in a fresh thread.

1. It inventories the follow-ups the change created (handover follow-ups, deferred findings and open items, unfiled out-of-scope findings, stale docs, and ticket state) and checks each item's premise using `close-out` rules under `orchestrate` gates.
2. The gate shows a short page: the outcome, at most five decisions (`C1`, `C2`, ...) with a reason and recommendation each, and a count of items that need nothing (the full inventory stays in its own file).
3. **Gate replies**:
   * `approve`: Accepts drafts and proposed repo edits, hands them over in full, and writes/deletes nothing. If ticket or branch items remain, the run lists them and keeps waiting.
   * `approve C2, C4`: Runs only those items and finishes.
   * `skip`: Finishes without running any items.
   * Any other text asks again.
4. Repo edits become a brief for a new run, which you start from any folder by invoking `orchestrate` with the brief's path; it gets a fresh worktree like any other new run. Comments/chat messages are drafts for you to post, and merged local branches are deleted only when approved. State folders are then archived.
5. If `orchestrate` created the run's worktree, the final report offers to remove it and lists any ignored files that would go with it. It removes the worktree only when you say yes and no work would be lost. It never removes a worktree it did not create.

**Automatic close-out watch (Claude desktop app only)**: A scheduled task can find newly finished runs, prepare the close-out page, and stop for approval. Enable it with `ctl.py watch enable` and a scheduled task, and pause the task to turn it off; see [watch.md](../skills/orchestrate/references/watch.md#setup) for setup steps and first-run checks. `<name> close-out` still works on every host.

---

## Requirements & Technical Reference

* **Requirements**: Authenticated `gh` CLI. A stack also needs `gh-stack` 0.2.1 or later (`gh extension install github/gh-stack`), Git 2.36 or later, and a `github.com` repository; without them, `orchestrate` offers to narrow the requirement to one branch with `narrow`.
* **Subagents**: Without subagents, `orchestrate` halts; use the standalone skills one by one (see [Skills Reference](skills.md)).
* **Internals**: State files, drift checks, retries, and gate rules are defined in [skills/orchestrate/](../skills/orchestrate/).
