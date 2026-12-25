# Agentic Engineering Workflows

`agent-workflows` is a collection of 21 coding-agent skills for delivering software through explicit, human-gated phases—from analysis and planning to implementation, verification, and release. Human approval gates keep you in control of scope and shipping decisions, while fresh-context reviews prevent long-thread bias from hiding bugs.

```mermaid
flowchart LR
    A["1. Analyze"] --> B["2. Plan & Approve"] --> C["3. Implement & Verify"] --> D["4. Fresh-Thread Review"] --> E["5. Release"]
```

## See `/orchestrate` in Action

Run `/orchestrate` to drive a requirement end to end with fresh subagents for each step:

```text
> /orchestrate Add rate limiting to /api/login (5 req/min per IP)

[plan] Grounded in src/auth/routes.py and tests/test_auth.py.
  Plan approval: scope covers middleware + 429 tests; Out of Scope: Redis cluster sync.
  See ~/.agent-workflows/my-app/feat/login-rate-limit/plan.md
> approve

[A1] Implemented middleware, added 4 unit tests, ran pytest (42 passed).
[B]  Fresh-thread review-branch: APPROVE (0 Critical, 0 Important, 1 Suggestion).
  Release approval: feat(auth): rate-limit login endpoint
  PR title/body ready for branch feat/login-rate-limit.
> approve

Opened PR #48: https://github.com/org/my-app/pull/48
```

## Quick Start

Install and update the skills with your coding agent's own commands:

| Host | Install | Update |
| :--- | :--- | :--- |
| Claude Code | `claude plugin marketplace add jrobertogarcia/agent-workflows`, then `claude plugin install agent-workflows@agent-workflows` | `claude plugin update agent-workflows@agent-workflows` |
| Codex (untested) | `codex plugin marketplace add jrobertogarcia/agent-workflows`, then `codex plugin add agent-workflows@agent-workflows` | `codex plugin marketplace upgrade agent-workflows` |
| Copilot (untested) | `copilot plugin marketplace add jrobertogarcia/agent-workflows`, then `copilot plugin install agent-workflows@agent-workflows` | `copilot plugin marketplace update agent-workflows`, then `copilot plugin update agent-workflows` |
| Antigravity (untested) | `agy plugin install https://github.com/jrobertogarcia/agent-workflows` | `agy plugin uninstall agent-workflows`, then the install command |
| Cursor, Devin, others | `npx skills add jrobertogarcia/agent-workflows --skill '*' -g -a cursor devin` | `npx skills update -g` |

* Antigravity needs App 2.29.0 or CLI 1.5.9 or later; Claude Code prefixes plugin commands with `/agent-workflows:` (for example, `/agent-workflows:orchestrate`).
* `orchestrate` and `review-pr` require subagents; on Claude Code, `orchestrate` runs each step on Opus.
* For other `npx skills` hosts, replace `cursor devin` with the [skills](https://github.com/vercel-labs/skills) agent name (`npx skills update -g` updates all global skills; add `--discover` for new ones).
* Every merge to `main` passing CI is tagged as the next patch release; plugins follow `main`.

<details>
<summary>Migrating from older <code>setup.py</code> installs</summary>

`setup.py install` now only prints the commands above. Remove old copies before installing the plugin so skills do not appear twice:

```bash
python3 ~/.local/share/agent-workflows/setup.py unlink
```

From a development checkout, run `python3 setup.py unlink` instead. Either command removes only files installed by this repository and keeps your own files; finish or pause active `orchestrate` runs first.

</details>

## Two Ways to Use It

### 1. Full Pipeline with `/orchestrate`

Use `/orchestrate` to automate planning, implementation, deterministic checks, fresh-context review, and PR creation (single PR or stacked PRs via `gh-stack`). See the [Orchestrate Guide](docs/orchestrate.md) for prompt templates, gate verbs, `unattended` mode, resuming across threads, and `close-out`.

### 2. Standalone Skills

Start with any individual skill—no pipeline required. High-value entry points:

* `review-branch`: Review your active branch diff in a fresh thread before opening a PR.
* `review-pr`: Review someone else's PR by link or number and draft comments without posting.
* `plan-implementation`: Write a grounded implementation plan and test scenarios before editing code.
* `root-cause`: Investigate a bug with falsifiable hypotheses before proposing fixes.

All 21 skills by phase (see the [Skills Reference](docs/skills.md) for descriptions and manifest links):

| Phase | Skills |
| :--- | :--- |
| Analyze | `research-web`, `review-story`, `root-cause`, `resolve-open-items` |
| Branch & break down | `create-branch`, `phase-breakdown` |
| Plan, implement, verify | `plan-implementation`, `simplify-diff`, `refactor-code`, `audit-tests`, `validate-commit`, `create-commit` |
| Hand over, review, release | `prepare-handover`, `review-branch`, `review-pr`, `create-pr`, `write-prose`, `close-out`, `distill-lessons`, `triage-feedback` |
| Orchestrate | `orchestrate` |

## Reliability

* **Fresh-context review**: `review-branch` runs in a clean thread or subagent with zero implementation history, catching blind spots the author thread misses.
* **Deterministic gates**: `ctl.py next` verifies clean trees, commit ancestry, and recorded test/handover evidence before advancing a layer.
* **Behavioral evals**: The [`evals/`](evals/README.md) harness measures `pass^k` across fixture tasks to catch skill regressions.

## Documentation & Development

* **Docs**: [docs/](docs/) ([Lifecycle](docs/lifecycle.md), [Orchestrate](docs/orchestrate.md), [Skills](docs/skills.md), [Stack Maintenance](docs/stack-maintenance.md)) · **Agent index**: [AGENTS.md](AGENTS.md) · **Evals**: [evals/README.md](evals/README.md)

```bash
python3 setup.py link                   # symlink skills into detected hosts (--force replaces existing)
python3 setup.py unlink                 # remove symlinks created by this checkout
python3 -m unittest discover -s tests   # run the full test suite
```
