"""GraphQL PR comment fetching, filtering, and comments.md rendering."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from git_pr import GhRunner, _proc_error, default_gh_runner
from paths import ControlPlaneError, atomic_write_text, branch_dir

REVIEW_THREADS_QUERY = """query($owner: String!, $repo: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $repo) { pullRequest(number: $number) {
    reviewThreads(first: 50, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes { isResolved isOutdated path line originalLine
        comments(first: 100) { pageInfo { hasNextPage } nodes { author { login } body url } } } } } } }"""

REVIEWS_QUERY = """query($owner: String!, $repo: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $repo) { pullRequest(number: $number) {
    reviews(first: 50, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes { author { login } state body url isMinimized } } } } }"""

COMMENTS_QUERY = """query($owner: String!, $repo: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $repo) { pullRequest(number: $number) {
    author { login }
    comments(first: 50, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes { author { login } body url isMinimized } } } } }"""

REOPEN_TIER_RE = re.compile(r"^\s*(small|large)\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)


def parse_paginated_json(raw: str) -> list[dict[str, Any]]:
    """Decode one or more concatenated JSON objects from `gh api --paginate` stdout."""
    decoder = json.JSONDecoder()
    pages: list[dict[str, Any]] = []
    idx = 0
    length = len(raw)
    while idx < length:
        while idx < length and raw[idx].isspace():
            idx += 1
        if idx >= length:
            break
        obj, end = decoder.raw_decode(raw, idx)
        if not isinstance(obj, dict):
            raise ControlPlaneError(f"Expected JSON object page from GraphQL, got {type(obj).__name__}")
        pages.append(obj)
        idx = end
    return pages


def _author_login(node: dict[str, Any] | None) -> str:
    if isinstance(node, dict):
        author = node.get("author")
        if isinstance(author, dict):
            login = author.get("login")
            if isinstance(login, str) and login:
                return login
    return "[ghost]"


def _parse_reopen_text(reopen_text: str | None) -> tuple[str, str]:
    if not reopen_text or not reopen_text.strip():
        return "none", ""
    match = REOPEN_TIER_RE.match(reopen_text)
    if match:
        return match.group(1).lower(), match.group(2).strip()
    return "none", reopen_text.strip()


def _run_graphql(
    worktree: str | Path,
    query_name: str,
    query: str,
    pr_number: int,
    *,
    owner: str,
    repo: str,
    gh: GhRunner,
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    res = gh(
        [
            "api",
            "graphql",
            "--paginate",
            "-F",
            f"owner={owner}",
            "-F",
            f"repo={repo}",
            "-F",
            f"number={pr_number}",
            "-f",
            f"query={query}",
        ],
        worktree,
    )
    if res.returncode != 0:
        return None, {
            "status": "HALT",
            "reason": "graphql_query_failed",
            "query": query_name,
            "error": _proc_error(res, f"gh api graphql ({query_name}) failed"),
        }
    pages = parse_paginated_json(res.stdout)
    for page in pages:
        if page.get("errors"):
            return None, {
                "status": "HALT",
                "reason": "graphql_errors",
                "query": query_name,
                "errors": page["errors"],
            }
    return pages, None


def _extract_pr_node(page: dict[str, Any]) -> dict[str, Any]:
    data = page.get("data")
    if not isinstance(data, dict):
        return {}
    repository = data.get("repository")
    if not isinstance(repository, dict):
        return {}
    pr = repository.get("pullRequest")
    return pr if isinstance(pr, dict) else {}


def _render_comments_md(
    human_tier: str,
    actionable: list[dict[str, Any]],
    pr_author_items: list[dict[str, Any]],
) -> str:
    lines: list[str] = [f"Human tier: {human_tier}", "", "## Comments", ""]
    for idx, item in enumerate(actionable, start=1):
        kind = item["kind"]
        lines.append(f"Comment {idx}: {kind}")
        if kind == "thread":
            loc = item["path"]
            if item.get("line") is not None:
                loc = f"{loc}:{item['line']}"
            lines.append(f"Author: {item['author']}")
            lines.append(f"Location: {loc}")
            if item.get("url"):
                lines.append(f"URL: {item['url']}")
            flags = item.get("flags") or []
            if flags:
                lines.append(f"Flags: {', '.join(flags)}")
            for comment in item["comments"]:
                label = f"{comment['author']} (PR author)" if comment["is_pr_author"] else comment["author"]
                lines.append(f"{label}:")
                lines.append(comment["body"])
        elif kind == "review body":
            lines.append(f"Author: {item['author']}")
            if item.get("state"):
                lines.append(f"State: {item['state']}")
            if item.get("url"):
                lines.append(f"URL: {item['url']}")
            lines.append(item["body"])
        elif kind == "conversation":
            lines.append(f"Author: {item['author']}")
            if item.get("url"):
                lines.append(f"URL: {item['url']}")
            lines.append(item["body"])
        else:
            lines.append("Author: human")
            lines.append(item["body"])
        lines.append("")

    lines.append("## PR author comments")
    lines.append("")
    if not pr_author_items:
        lines.append("none")
    else:
        for entry in pr_author_items:
            kind = entry["kind"]
            lines.append(f"({kind}) {entry['author']}:")
            if entry.get("location"):
                lines.append(f"Location: {entry['location']}")
            if entry.get("url"):
                lines.append(f"URL: {entry['url']}")
            lines.append(entry["body"])
            lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


def fetch_comments(
    worktree: str | Path,
    pr_number: int,
    *,
    output_path: str | Path | None = None,
    state_root: str | Path | None = None,
    branch: str | None = None,
    reopen_text: str | None = None,
    owner: str = "{owner}",
    repo: str = "{repo}",
    gh_runner: GhRunner | None = None,
) -> dict[str, Any]:
    """Fetch PR review threads, reviews, and conversation comments and render comments.md."""
    if not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number <= 0:
        raise ValueError(f"Invalid PR number: {pr_number!r}")

    gh = gh_runner or default_gh_runner

    thread_pages, halt = _run_graphql(
        worktree, "reviewThreads", REVIEW_THREADS_QUERY, pr_number, owner=owner, repo=repo, gh=gh
    )
    if halt is not None:
        return halt

    review_pages, halt = _run_graphql(
        worktree, "reviews", REVIEWS_QUERY, pr_number, owner=owner, repo=repo, gh=gh
    )
    if halt is not None:
        return halt

    comment_pages, halt = _run_graphql(
        worktree, "comments", COMMENTS_QUERY, pr_number, owner=owner, repo=repo, gh=gh
    )
    if halt is not None:
        return halt

    pr_author = "[ghost]"
    for page in comment_pages or []:
        pr_node = _extract_pr_node(page)
        if isinstance(pr_node.get("author"), dict) and pr_node["author"].get("login"):
            pr_author = str(pr_node["author"]["login"])
            break

    actionable: list[dict[str, Any]] = []
    pr_author_items: list[dict[str, Any]] = []

    # 1. Review threads
    for page in thread_pages or []:
        pr_node = _extract_pr_node(page)
        threads_conn = pr_node.get("reviewThreads")
        nodes = threads_conn.get("nodes") if isinstance(threads_conn, dict) else None
        for thread in nodes or []:
            if not isinstance(thread, dict) or thread.get("isResolved"):
                continue
            comments_conn = thread.get("comments") if isinstance(thread.get("comments"), dict) else {}
            c_nodes = comments_conn.get("nodes") if isinstance(comments_conn.get("nodes"), list) else []
            parsed_comments: list[dict[str, Any]] = []
            for c in c_nodes:
                if not isinstance(c, dict):
                    continue
                author = _author_login(c)
                parsed_comments.append(
                    {
                        "author": author,
                        "is_pr_author": author == pr_author,
                        "body": str(c.get("body") or ""),
                        "url": str(c.get("url") or ""),
                    }
                )
            if not parsed_comments:
                continue

            line_num = thread.get("line") if thread.get("line") is not None else thread.get("originalLine")
            path = str(thread.get("path") or "")
            non_author = [c for c in parsed_comments if not c["is_pr_author"]]
            if non_author:
                flags: list[str] = []
                if thread.get("isOutdated"):
                    flags.append("outdated")
                page_info = comments_conn.get("pageInfo") if isinstance(comments_conn.get("pageInfo"), dict) else {}
                if page_info.get("hasNextPage"):
                    flags.append("truncated")
                actionable.append(
                    {
                        "kind": "thread",
                        "author": non_author[0]["author"],
                        "path": path,
                        "line": line_num,
                        "url": parsed_comments[0]["url"],
                        "flags": flags,
                        "comments": parsed_comments,
                    }
                )
            else:
                loc = f"{path}:{line_num}" if line_num is not None else path
                combined = "\n\n".join(c["body"] for c in parsed_comments)
                pr_author_items.append(
                    {
                        "kind": "thread",
                        "author": pr_author,
                        "location": loc,
                        "url": parsed_comments[0]["url"],
                        "body": combined,
                    }
                )

    # 2. Reviews
    for page in review_pages or []:
        pr_node = _extract_pr_node(page)
        reviews_conn = pr_node.get("reviews")
        nodes = reviews_conn.get("nodes") if isinstance(reviews_conn, dict) else None
        for review in nodes or []:
            if not isinstance(review, dict) or review.get("isMinimized"):
                continue
            body = str(review.get("body") or "")
            if not body.strip():
                continue
            author = _author_login(review)
            entry = {
                "kind": "review body",
                "author": author,
                "state": str(review.get("state") or ""),
                "url": str(review.get("url") or ""),
                "body": body,
            }
            if author != pr_author:
                actionable.append(entry)
            else:
                pr_author_items.append(entry)

    # 3. Conversation comments
    for page in comment_pages or []:
        pr_node = _extract_pr_node(page)
        comments_conn = pr_node.get("comments")
        nodes = comments_conn.get("nodes") if isinstance(comments_conn, dict) else None
        for comment in nodes or []:
            if not isinstance(comment, dict) or comment.get("isMinimized"):
                continue
            body = str(comment.get("body") or "")
            if not body.strip():
                continue
            author = _author_login(comment)
            entry = {
                "kind": "conversation",
                "author": author,
                "url": str(comment.get("url") or ""),
                "body": body,
            }
            if author != pr_author:
                actionable.append(entry)
            else:
                pr_author_items.append(entry)

    # 4. Reopen text
    human_tier, human_body = _parse_reopen_text(reopen_text)
    if human_body:
        actionable.append(
            {
                "kind": "from the human",
                "author": "human",
                "body": human_body,
            }
        )

    if not actionable:
        return {
            "status": "NO_COMMENTS",
            "count": 0,
            "message": "no unresolved review comments",
        }

    rendered = _render_comments_md(human_tier, actionable, pr_author_items)

    target_path: Path | None = None
    if output_path is not None:
        target_path = Path(output_path)
    elif state_root is not None and branch is not None:
        target_path = branch_dir(state_root, branch) / "comments.md"

    deleted_replies = False
    if target_path is not None:
        replies_path = target_path.parent / "replies.md"
        if replies_path.is_file():
            replies_path.unlink()
            deleted_replies = True
        atomic_write_text(target_path, rendered)

    return {
        "status": "OK",
        "count": len(actionable),
        "human_tier": human_tier,
        "pr_author": pr_author,
        "pr_author_comments_count": len(pr_author_items),
        "output_path": str(target_path) if target_path is not None else None,
        "deleted_replies": deleted_replies,
    }
