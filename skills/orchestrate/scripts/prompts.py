"""Self-contained step-prompt assembly for orchestrate worker dispatches."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from checks import COMMITTING_STEPS, STEP_TOKENS, validate_step_id

WORKER_RULES = Path(__file__).resolve().parent.parent / "worker.md"

OVERRIDE_SENTENCE = (
    "The human's answers in requirements.md override resolve.md; "
    "an unanswered Needs you item takes its recommended option."
)

SEQUENTIAL_RESOLVE_OVERRIDE = (
    "Run in-thread sequentially without spawning nested subagents "
    "(caller override for resolve-open-items step 3)."
)

CLOSE_OUT_READ_ONLY = (
    "The worktree may be the human's own checkout with uncommitted work: change nothing in the worktree, "
    "run no git command that writes (`git fetch` included), and skip your clean-tree restore. "
    "It may also be behind the merge: check file premises on the trunk with `gh api` GET, or mark \"premise unverified\"."
)

_INPUT_LABELS: dict[str, str] = {
    "requirements": "requirements.md",
    "stack_resolve": "stack resolve.md",
    "branch_resolve": "branch resolve.md",
    "plan": "plan.md",
    "prior_plan": "prior plan.md",
    "plan_feedback": "plan-feedback.md",
    "fix_input": "fix-input.md",
    "comments": "comments.md",
    "review": "review.md",
    "handover": "handover.md",
    "pr_draft": "pr-draft.md",
    "feedback": "feedback",
    "source": "source",
    "item_kind": "item kind",
    "stack_json": "stack.json",
    "decisions": "decisions.md",
    "roadblocks": "roadblocks.md",
    "inventory": "inventory.md",
    "inventory_previous": "inventory-previous.md",
    "resolve_close_out": "resolve-close-out.md",
    "tickets_previous": "tickets-previous.md",
    "approved_items": "approved C items",
    "parent_pr_url": "parent PR URL",
    "target": "target branch",
    "base_sha": "base_sha",
    "fix_base": "fix_base",
    "layer_scopes": "layer scopes",
    "upper_layers": "open upper layers",
    "commits": "existing commits",
    "layer_dirs": "layer directories",
}


def resolve_guidelines(worktree: str | Path) -> str | None:
    """Return 'AGENTS.md' or 'CLAUDE.md' if present in worktree, else None."""
    wt = Path(worktree)
    for name in ("AGENTS.md", "CLAUDE.md"):
        if (wt / name).is_file():
            return name
    return None


def resolve_skill_reference(repo_root: str | Path, skill_name: str) -> str:
    """Return local SKILL.md path if present under repo_root/skills, else installed-skill reference."""
    candidate = Path(repo_root) / "skills" / skill_name / "SKILL.md"
    if candidate.is_file():
        return str(candidate)
    return f"the installed `{skill_name}` skill"


_SIMPLE_SKILL_MAP: dict[str, str] = {
    "story": "review-story",
    "decompose": "phase-breakdown",
    "plan": "plan-implementation",
    "resolve": "resolve-open-items",
    "B": "review-branch",
    "draft": "create-pr",
    "upper-check": "validate-commit",
}


def _skill_line(step_id: str, repo_root: str | Path, inputs: dict[str, Any]) -> str:
    if step_id in _SIMPLE_SKILL_MAP:
        return resolve_skill_reference(repo_root, _SIMPLE_SKILL_MAP[step_id])
    if step_id in COMMITTING_STEPS:
        commit_ref = resolve_skill_reference(repo_root, "create-commit")
        plan_path = inputs.get("plan")
        if plan_path:
            return f"the approved plan at {plan_path}, committing per {commit_ref}"
        val_ref = resolve_skill_reference(repo_root, "validate-commit")
        return f"{val_ref}, committing per {commit_ref}"
    if step_id == "replies":
        return "the reply drafting instructions below"
    if step_id == "inventory":
        return f"{resolve_skill_reference(repo_root, 'close-out')} (steps 3-4 only)"
    if step_id == "tickets":
        return f"{resolve_skill_reference(repo_root, 'close-out')} (step 7 Ticket writes)"
    raise ValueError(f"Unsupported step_id: {step_id!r}")


def _format_inputs(inputs: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for key, val in inputs.items():
        if val is None or val == "" or val == []:
            continue
        label = _INPUT_LABELS.get(key, key)
        if isinstance(val, (list, tuple)):
            formatted = ", ".join(str(v) for v in val)
            lines.append(f"- {label}: {formatted}")
        else:
            lines.append(f"- {label}: {val}")
    return lines


def _plan_instructions(
    branch: str | None,
    options: dict[str, Any],
) -> list[str]:
    plan_path = options.get("plan_path", "<plan.md path>")
    parts = [
        "Ground directly in the codebase and resolve codebase-answerable questions inline.",
        f"Read-only except atomic write (tmp + mv -f) to {plan_path} and your report.",
    ]
    if options.get("replan"):
        parts.append("On re-plan, read prior plan.md first and revise per plan-feedback.md.")
    if options.get("planning_redispatch"):
        parts.append("With branch resolve.md, adopt Settled answers and assume Needs you recommended options.")
    if options.get("multi_layer"):
        parts.append("Plan only the marked layer's scope.")
    if options.get("existing_commits"):
        parts.append("Note existing commits to keep or revert.")
    parts.append("Carry research qualifiers verbatim. Number Open Questions & Assumptions.")
    branch_clause = (
        "`Branch: <Conventional Commits name>` (required when `Escalation: none`), "
        if branch is None
        else ""
    )
    parts.append(
        f"Closing lines: `Escalation: none | multi-pr | high-ambiguity`, "
        f"{branch_clause}and second-to-last line `Open items: <n>`."
    )
    return parts


def _resolve_instructions(repo_root: str | Path, options: dict[str, Any]) -> list[str]:
    purpose = options.get("purpose", "story")
    parts = [
        SEQUENTIAL_RESOLVE_OVERRIDE,
        "Report full per-item findings plus Settled and Needs you lists. Return `NEEDS-DECISION` when Needs you is non-empty, else `SETTLED`.",
    ]
    if purpose == "plan":
        parts.append("Second-to-last line: `Plan changes: <n>`.")
    elif purpose == "close-out":
        page_path = options.get("page_path", "<close-out.md path>")
        close_out_ref = resolve_skill_reference(repo_root, "close-out")
        parts.append(
            "Verify each item's premise and smallest action, keeping `C<n>` numbering. "
            f"Then write the human's page atomically to {page_path} per {close_out_ref} step 6, parts 1-4 only "
            "(orchestrate prints the replies). Name `inventory.md` by absolute path, not `show C<n>`, as where the rest is, "
            "and copy each ticket item's `Text:` verbatim from it. "
            "An item whose premise fails gets `Recommend: skip` and the reason. "
            "Second-to-last line: `Inventory changes: <n>`."
        )
        parts.append(CLOSE_OUT_READ_ONLY)
    elif purpose == "triage":
        parts.append(
            "Keep numbering. Check each comment at `HEAD` (including outdated). "
            "Mark `already answered` if `## PR author comments` answers it and `HEAD` needs no change. "
            "For each fix, sweep `HEAD` and each listed upper layer (`git grep <pattern> <branch>`), "
            "labeling hits `this diff`, `layer <branch>`, or `pre-existing` (fix only `this diff`). "
            "Judge `Tier: small` against `plan.md`'s `Goal` and `Out of Scope` (no rigid file-list locking; "
            "`Tier: small` if inside `Goal` and not `Out of Scope`, else `Tier: large`). "
            "Closing lines: `Item <n>: <fix|defer|discuss|already answered> Tier: <small|large> <settled|needs-you>`."
        )
    return parts


def _committing_instructions(
    step_id: str,
    repo_root: str | Path,
    inputs: dict[str, Any],
    options: dict[str, Any],
) -> list[str]:
    base_sha = options.get("base_sha") or inputs.get("base_sha") or "<base_sha>"
    handover_path = options.get("handover_path") or inputs.get("handover") or "<handover.md path>"
    val_ref = resolve_skill_reference(repo_root, "validate-commit")
    handover_ref = resolve_skill_reference(repo_root, "prepare-handover")
    commit_ref = resolve_skill_reference(repo_root, "create-commit")

    parts = [
        "Judge scope against `plan.md`'s `Goal` and `Out of Scope` with no hard file/line cap (no rigid file-list locking). "
        "If work falls outside `Goal` or touches `Out of Scope`, commit nothing and stop.",
    ]

    if step_id == "A1":
        refactor_ref = resolve_skill_reference(repo_root, "refactor-code")
        simplify_ref = resolve_skill_reference(repo_root, "simplify-diff")
        parts.append(
            f"Execute `plan.md` within `Goal` and `Out of Scope`, skipping committed work. "
            f"After the last implementation commit, audit `git diff {base_sha}...HEAD` per {refactor_ref} "
            f"and apply behavior-preserving restructures only to changed files (never `Out of Scope`), "
            f"then audit per {simplify_ref} and apply only Safe Cuts and Simplifications within `Goal` / `Out of Scope`; "
            f"commit each pass separately per {commit_ref}. "
            f"List out-of-scope restructures or Scope Reductions under `## Out of scope`."
        )
    elif step_id in ("A1-fix", "A1f"):
        parts.append(
            f"Address `fix-input.md` (if `Selected:` is present, only selected items + `## <step id>` sections are in scope; "
            f"`## Source` is context) and finish any remaining `plan.md` work within `Goal` / `Out of Scope`, "
            f"committing per {commit_ref}."
        )
    elif step_id == "A1-verify":
        parts.append(
            f"Run full repository checks and tests, fix any in-scope failures within `Goal` / `Out of Scope`, "
            f"commit if needed per {commit_ref}, and refresh `handover.md`."
        )

    parts.append(
        f"Run full repo verification per {val_ref} (discovering repo CI checks) and fix in-scope failures in the same context. "
        f"Return `FAIL-UNRELATED` only when each remaining failure reproduces at `{base_sha}` in "
        f"`git worktree add --detach \"$(mktemp -d)\" {base_sha}` (removed with `git worktree remove --force`); "
        f"if a failing check cannot be verified there, list it as "
        f"`Not run: <check> — changes review or rollout: <yes|no>` and return `FAIL-UNRELATED` "
        f"(in unattended mode, any unverified `Not run:` entry blocks). "
        f"List `FAIL-UNRELATED` failures under `## Out of scope`."
    )
    parts.append(
        f"Unless returning `FAIL-IN-SCOPE`, write {handover_path} atomically per {handover_ref} with "
        f"line 1 `Branch tip: <git rev-parse HEAD>`, a `## Verification` section with recorded check results "
        f"(or an explicit `No automated checks defined` marker), any `Not run:` entries, artifact links, "
        f"and verbatim research qualifiers."
    )
    return parts


def _review_b_instructions(inputs: dict[str, Any], options: dict[str, Any]) -> list[str]:
    target = options.get("target") or inputs.get("target") or "<target>"
    base_sha = options.get("base_sha") or inputs.get("base_sha") or "<base_sha>"
    fix_diff = bool(options.get("fix_diff"))
    fix_base = options.get("fix_base") or inputs.get("fix_base") or "<fix_base>"
    diff_cmd = f"git diff {fix_base}...HEAD" if fix_diff else f"git diff {base_sha}...HEAD"

    parts = [
        f"Target `{target}`; review `{diff_cmd}`.",
        "Check against `requirements.md`, `plan.md` (`Goal` and `Out of Scope`, with no rigid file-list locking), and repo guidelines; do not re-raise Settled items.",
        "You may run lightweight read-only targeted verification commands on changed files only when applicable "
        "(bounded to changed-file tests/linters; never run full repo test suites, never mutate tracked or untracked files or commits, and leave the working tree clean).",
        "Number findings most-severe first with action (`fix`/`defer`/`discuss`) and tier (`small` if inside `plan.md`'s `Goal` and not `Out of Scope`, else `large`).",
    ]
    closing = (
        "Closing lines: `Finding <n>: <Critical|Important|Suggestion|Nitpick> <New|carried>`, "
        "then `Item <n>: <fix|defer|discuss> Tier: <small|large> <settled|needs-you>` (`needs-you` iff `discuss`), "
    )
    if fix_diff:
        closing += "`New blocking: <n>`, "
    closing += "and second-to-last line `Open items: <n>`."
    parts.append(closing)
    return parts


def _step_instructions(
    step_id: str,
    repo_root: str | Path,
    branch: str | None,
    inputs: dict[str, Any],
    options: dict[str, Any],
) -> list[str]:
    if step_id == "story":
        return ["Number clarifying questions. Second-to-last line: `Open items: <n>`."]
    if step_id == "decompose":
        return [
            "Split into layers, bottom first (~400 changed lines/layer; 1 layer if it fits). "
            "Per layer: `Branch: <Conventional Commits name>` then `Scope: <deliverables, verification, and what other layers own>`. "
            "Second-to-last line: `Layers: <n>`."
        ]
    if step_id == "plan":
        return _plan_instructions(branch, options)
    if step_id == "resolve":
        return _resolve_instructions(repo_root, options)
    if step_id in COMMITTING_STEPS:
        return _committing_instructions(step_id, repo_root, inputs, options)
    if step_id == "B":
        return _review_b_instructions(inputs, options)
    if step_id == "draft":
        target = options.get("target") or inputs.get("target") or "<target>"
        base_sha = options.get("base_sha") or inputs.get("base_sha") or "<base_sha>"
        draft_path = options.get("pr_draft_path", "<pr-draft.md path>")
        parts = [
            f"Base `{target}`, diff `git diff {base_sha}...HEAD`, Draft-only: yes. "
            f"Run `create-pr` step 2 template command, pass `Template: <path or none>`.",
        ]
        if inputs.get("review"):
            parts.append("Surface non-blocking Suggestion/Nitpick notes from `review.md` in the PR draft.")
        if options.get("redraft"):
            parts.append("On redraft, revise current `pr-draft.md` per feedback under body rules.")
        parts.append(
            f"Write {draft_path}: line 1 `Branch tip: <HEAD>`, line 2 `Missing links: <kinds or none>`, "
            f"line 3 `Title: <title>`, blank line, then body."
        )
        return parts
    if step_id == "replies":
        replies_path = options.get("replies_path", "<replies.md path>")
        return [
            f"Write {replies_path}. Line 1: `Branch tip: <git rev-parse HEAD>`. "
            "Draft warm, casual teammate replies with no preamble or sign-off: one 1-2 sentence draft per thread headed `Comment <n>` and URL, "
            "plus one combined top-level draft per reviewer. Skip empty/approval-only, `already answered`, and human items. Commit nothing; never post."
        ]
    if step_id == "upper-check":
        target_branch = branch or options.get("upper_branch") or "<branch>"
        return [
            f"Run in detached temporary worktree `git worktree add --detach \"$(mktemp -d)\" {target_branch}` "
            f"(fix/commit nothing; remove with `git worktree remove --force`). "
            f"Return `FAIL-UNRELATED` only if reproduced at `origin/{target_branch}`, "
            f"listing unverified checks under `Not run:` and `FAIL-UNRELATED` failures under `## Out of scope`."
        ]
    if step_id == "inventory":
        return [
            "Inventory follow-ups from handover, `roadblocks.md`, `review.md` `defer`, `resolve.md`, and `## Out of scope` lines in all reports (`prev/` included). "
            "Mark `CLOSED` layers 'not shipped'; add one `branch` item per `MERGED` layer with a local branch. "
            "Shape: `## Links` (+ `Missing links:`), then `## C<n>` (`C<n>: <kind> — <source> — <action>`, `Destination:`, `Read:`, `Links:`, `Missing links:`, `Text:`). "
            "If a ticket cannot be read, never drop it: add a `draft` item `check <KEY> by hand`, marked \"premise unverified\". "
            "Second-to-last line: `Open items: <n>`.",
            CLOSE_OUT_READ_ONLY,
        ]
    if step_id == "tickets":
        return [
            "Write only named approved items in order; skip items recorded `written`/`mismatch` in `tickets-previous.md`. "
            "Closing lines: `C<n>: <written|mismatch|skipped|draft> <URL or ->`.",
            CLOSE_OUT_READ_ONLY,
        ]
    raise ValueError(f"Unsupported step_id: {step_id!r}")


def assemble_prompt(
    step_id: str,
    *,
    worktree: str | Path,
    report_path: str | Path,
    repo_root: str | Path,
    branch: str | None = None,
    inputs: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble a self-contained step prompt and dispatch metadata."""
    validate_step_id(step_id)

    in_map = dict(inputs or {})
    opt_map = dict(options or {})
    tokens = STEP_TOKENS[step_id]

    lines: list[str] = []
    if branch is not None:
        lines.append(f"Work only in {worktree}, on branch {branch}.")
    else:
        lines.append(f"Work only in {worktree}.")
    lines.append(
        f"First read {WORKER_RULES} and follow it for the whole step; this prompt wins where they differ."
    )

    lines.append(f"Step {step_id}: follow {_skill_line(step_id, repo_root, in_map)}.")

    guidelines = opt_map["guidelines"] if "guidelines" in opt_map else resolve_guidelines(worktree)
    if guidelines:
        lines.append(f"Repo guidelines: {guidelines}.")

    input_lines = _format_inputs(in_map)
    if input_lines:
        lines.append("Inputs:")
        lines.extend(input_lines)

    instructions = _step_instructions(step_id, repo_root, branch, in_map, opt_map)
    if in_map.get("requirements") and (in_map.get("stack_resolve") or in_map.get("branch_resolve")):
        instructions.append(OVERRIDE_SENTENCE)

    lines.append("Instructions:")
    lines.extend(instructions)

    token_spec = " | ".join(tokens)
    lines.append(
        f"Report to {report_path}. Your reply is only `Report: {report_path}`, "
        f"`Summary: <one line: the outcome, or a failure's root cause>`, "
        f"the lines these instructions ask for, and last `Result: <{token_spec}>`, "
        f"or `Result: STOPPED` if you stopped."
    )

    return {
        "step_id": step_id,
        "prompt": "\n".join(lines),
        "report_path": str(report_path),
        "tokens": list(tokens),
        "committing": step_id in COMMITTING_STEPS,
    }
