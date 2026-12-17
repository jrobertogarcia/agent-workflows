#!/usr/bin/env python3
"""Deterministic, strictly read-only PR triage helper for the review-pr skill."""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
from pathlib import PurePosixPath
from typing import Any, Callable
from urllib.parse import quote

REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
ACTIONS_RUN_ID_RE = re.compile(r"/actions/runs/(\d+)")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

# Invisible Unicode: bidi overrides/isolates, zero-width/format chars, Unicode Tags.
INVISIBLE_UNICODE_RE = re.compile(
    r"[\u202A-\u202E\u2066-\u2069\u200E\u200F\u061C\u200B-\u200D\uFEFF\u2060\U000E0000-\U000E007F]"
)

MAX_REST_PR_FILES = 3000
MAX_COMPARE_FILES = 300
MAX_BLOB_BYTES = 2 * 1024 * 1024  # 2 MB cap for decoded blob text
MAX_LOG_CHARS = 4000
FAILING_CONCLUSIONS = frozenset({"failure", "timed_out", "action_required", "startup_failure"})

BASE_GUIDANCE_PATHS = (
    "AGENTS.md",
    "CLAUDE.md",
    "REVIEW.md",
    ".github/copilot-instructions.md",
    "CONTRIBUTING.md",
)

GUIDANCE_EXACT_NAMES = frozenset(
    {
        "agents.md",
        "claude.md",
        "review.md",
        "contributing.md",
    }
)
GUIDANCE_EXACT_PATHS = frozenset(
    {
        ".github/copilot-instructions.md",
    }
)
GUIDANCE_PREFIXES = (
    ".cursor/rules/",
    ".windsurf/rules/",
    ".github/instructions/",
)

LOCKFILE_NAMES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "cargo.lock",
        "poetry.lock",
        "uv.lock",
        "gemfile.lock",
        "composer.lock",
        "go.sum",
        "pipfile.lock",
        "shrinkwrap.yaml",
        "flake.lock",
    }
)
GENERATED_PREFIXES = (
    "vendor/",
    "node_modules/",
    "dist/",
    "build/",
    "__snapshots__/",
)
GENERATED_SUFFIXES = (
    ".lock",
    ".snap",
    ".min.js",
    ".min.css",
    ".pb.go",
    "_pb2.py",
    "_pb2_grpc.py",
    ".generated.ts",
    ".generated.js",
    ".generated.py",
    ".generated.go",
    ".gen.go",
    ".gen.ts",
)

TEST_DIR_PARTS = frozenset({"tests", "test", "__tests__", "spec", "specs"})

HIGH_RISK_PATTERNS = (
    re.compile(r"(?:^|/)(?:auth|oauth|jwt|session|rbac|acl|perm|crypt|secret|token|security)(?:[/_.-]|$)", re.IGNORECASE),
    re.compile(r"(?:^|/)(?:migrations?|alembic|schema)(?:[/_.-]|$)|\.sql$", re.IGNORECASE),
    re.compile(r"(?:^|/)(?:lock|mutex|queue|worker|state|cache|transaction|concurrency)(?:[/_.-]|$)", re.IGNORECASE),
    re.compile(r"(?:^|/)(?:api|routes?|router|endpoints?|contracts?|openapi|swagger|graphql)(?:[/_.-]|$)|\.proto$", re.IGNORECASE),
)

PR_VIEW_FIELDS = (
    "number,title,body,author,isDraft,headRefName,headRefOid,baseRefName,"
    "isCrossRepository,closingIssuesReferences,statusCheckRollup,commits,"
    "comments,reviews,latestReviews"
)


class TriageError(RuntimeError):
    """Raised when a required read-only GitHub query fails."""


def _default_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=timeout,
    )


RunnerFn = Callable[[list[str], int], subprocess.CompletedProcess[str]]


def validate_repo(repo: str) -> str:
    if not REPO_RE.match(repo):
        raise ValueError(f"Invalid repo format (expected owner/repo): {repo!r}")
    return repo


def validate_pr_number(pr: int) -> int:
    if not isinstance(pr, int) or pr <= 0:
        raise ValueError(f"Invalid PR number: {pr!r}")
    return pr


def _normalize_path(path: str) -> str:
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def is_guidance_file(path: str) -> bool:
    norm = _normalize_path(path).lower()
    if norm in GUIDANCE_EXACT_PATHS:
        return True
    if any(norm.startswith(prefix) for prefix in GUIDANCE_PREFIXES):
        return True
    name = PurePosixPath(norm).name
    return name in GUIDANCE_EXACT_NAMES


def is_mechanical_or_generated(path: str, status: str = "", changes: int = 1) -> bool:
    if status == "renamed" and changes == 0:
        return True
    norm = _normalize_path(path).lower()
    parts = PurePosixPath(norm).parts
    name = parts[-1] if parts else norm
    if name in LOCKFILE_NAMES:
        return True
    if any(norm.startswith(prefix) for prefix in GENERATED_PREFIXES):
        return True
    if "__snapshots__" in parts or "vendor" in parts:
        return True
    if any(norm.endswith(suffix) for suffix in GENERATED_SUFFIXES):
        return True
    return False


def is_test_file(path: str) -> bool:
    norm = _normalize_path(path).lower()
    parts = PurePosixPath(norm).parts
    if any(part in TEST_DIR_PARTS for part in parts[:-1]):
        return True
    name = parts[-1] if parts else norm
    stem = PurePosixPath(name).stem
    return (
        name.startswith("test_")
        or stem.endswith("_test")
        or ".test." in name
        or ".spec." in name
    )


def is_high_risk_code(path: str) -> bool:
    norm = _normalize_path(path)
    return any(pattern.search(norm) for pattern in HIGH_RISK_PATTERNS)


def classify_file(file_entry: dict[str, Any]) -> str:
    """Classify a PR file into high_risk, mechanical_generated, tests, or core_logic."""
    path = str(file_entry.get("filename") or "")
    status = str(file_entry.get("status") or "")
    changes = int(file_entry.get("changes") or 0)
    if is_guidance_file(path):
        return "high_risk"
    if is_mechanical_or_generated(path, status=status, changes=changes):
        return "mechanical_generated"
    if is_test_file(path):
        return "tests"
    if is_high_risk_code(path):
        return "high_risk"
    return "core_logic"


def compute_size_tier(non_generated_loc: int, non_generated_files: int) -> str:
    """Assign Small (<200 LOC, <=25 files), Medium (200-1000 LOC, <=25 files), or Large."""
    if non_generated_loc > 1000 or non_generated_files > 25:
        return "Large"
    if non_generated_loc >= 200:
        return "Medium"
    return "Small"


def sanitize_untrusted_text(
    text: str, field_name: str
) -> tuple[str, list[dict[str, Any]]]:
    """Strip invisible Unicode and hidden HTML comments, returning cleaned text and flags."""
    if not text:
        return "", []

    flags: list[dict[str, Any]] = []
    invisible_matches = INVISIBLE_UNICODE_RE.findall(text)
    cleaned = text
    if invisible_matches:
        codepoints = sorted({f"U+{ord(ch):04X}" for ch in invisible_matches})
        flags.append(
            {
                "kind": "invisible_unicode",
                "field": field_name,
                "count": len(invisible_matches),
                "codepoints": codepoints,
            }
        )
        cleaned = INVISIBLE_UNICODE_RE.sub("", cleaned)

    html_comments = HTML_COMMENT_RE.findall(cleaned)
    if html_comments:
        flags.append(
            {
                "kind": "hidden_html_comment",
                "field": field_name,
                "count": len(html_comments),
            }
        )
        cleaned = HTML_COMMENT_RE.sub("", cleaned)

    return cleaned, flags


def wrap_untrusted_xml(tag: str, content: str) -> str:
    """Wrap untrusted text in XML data tags, escaping closing-tag collisions."""
    closing_re = re.compile(rf"</\s*{re.escape(tag)}\b", re.IGNORECASE)
    safe_content = closing_re.sub(f"&lt;/{tag}", content)
    return f"<{tag}>\n{safe_content}\n</{tag}>"


def _gh_json(
    args: list[str], runner: RunnerFn, timeout: int = 30
) -> tuple[Any, str | None]:
    try:
        proc = runner(["gh", *args], timeout)
    except subprocess.TimeoutExpired:
        return None, f"command timed out: gh {' '.join(args)}"
    except OSError as exc:
        return None, f"failed to invoke gh: {exc}"
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        return None, err
    if not proc.stdout.strip():
        return None, None
    try:
        return json.loads(proc.stdout), None
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON from gh: {exc}"


def paginate_pr_files(
    repo: str, pr: int, runner: RunnerFn = _default_runner
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Paginate repos/<owner>/<repo>/pulls/<n>/files with per_page=100."""
    files: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    page = 1
    while True:
        endpoint = f"repos/{repo}/pulls/{pr}/files?per_page=100&page={page}"
        data, err = _gh_json(["api", endpoint], runner)
        if err is not None:
            gaps.append(
                {
                    "kind": "pr_files_pagination_error",
                    "page": page,
                    "detail": err,
                }
            )
            break
        if not isinstance(data, list) or not data:
            break
        files.extend(data)
        if len(data) < 100:
            break
        if len(files) >= MAX_REST_PR_FILES:
            gaps.append(
                {
                    "kind": "pr_files_rest_cap_reached",
                    "count": len(files),
                    "detail": "GitHub REST pulls/<n>/files 3,000-file cap reached; remaining files are unverified.",
                }
            )
            break
        page += 1
    return files, gaps


def fetch_blob_text(
    repo: str,
    blob_sha: str,
    runner: RunnerFn = _default_runner,
    max_bytes: int = MAX_BLOB_BYTES,
) -> tuple[str | None, str | None]:
    """Fetch a >1 MB text file via Git Blobs API with base64 decoding and size/binary guards."""
    if not SHA_RE.match(blob_sha):
        return None, f"invalid blob sha: {blob_sha!r}"
    data, err = _gh_json(["api", f"repos/{repo}/git/blobs/{blob_sha}"], runner)
    if err is not None:
        return None, err
    if not isinstance(data, dict):
        return None, "unexpected blob payload"
    size = int(data.get("size") or 0)
    if size > max_bytes:
        return None, f"blob size {size} exceeds {max_bytes}-byte guard"
    raw_content = data.get("content")
    encoding = str(data.get("encoding") or "")
    if not isinstance(raw_content, str):
        return None, "blob payload missing content"
    try:
        if encoding == "base64":
            decoded = base64.b64decode(raw_content)
        else:
            decoded = raw_content.encode("utf-8")
    except (ValueError, UnicodeError) as exc:
        return None, f"blob decode failed: {exc}"
    if len(decoded) > max_bytes:
        return None, f"decoded blob size {len(decoded)} exceeds {max_bytes}-byte guard"
    if b"\x00" in decoded:
        return None, "binary blob (contains NUL bytes)"
    try:
        return decoded.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, f"non-UTF-8 blob: {exc}"


def fetch_base_guidance(
    repo: str, base_ref: str, runner: RunnerFn = _default_runner
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Read repo guidance files strictly at baseRefName, never headRefOid."""
    found: dict[str, dict[str, Any]] = {}
    gaps: list[dict[str, Any]] = []
    ref_q = quote(base_ref, safe="")
    for path in BASE_GUIDANCE_PATHS:
        path_q = quote(path, safe="/")
        data, err = _gh_json(
            ["api", f"repos/{repo}/contents/{path_q}?ref={ref_q}"], runner
        )
        if err is not None:
            if "404" in err or "Not Found" in err:
                continue
            gaps.append(
                {
                    "kind": "base_guidance_unreadable",
                    "path": path,
                    "ref": base_ref,
                    "detail": err,
                }
            )
            continue
        if not isinstance(data, dict):
            continue
        content_text: str | None = None
        if isinstance(data.get("content"), str) and data.get("content"):
            try:
                content_text = base64.b64decode(data["content"]).decode("utf-8")
            except (ValueError, UnicodeDecodeError) as exc:
                gaps.append(
                    {
                        "kind": "base_guidance_decode_error",
                        "path": path,
                        "ref": base_ref,
                        "detail": str(exc),
                    }
                )
                continue
        elif isinstance(data.get("sha"), str):
            content_text, blob_err = fetch_blob_text(repo, data["sha"], runner=runner)
            if blob_err is not None:
                gaps.append(
                    {
                        "kind": "base_guidance_blob_unreadable",
                        "path": path,
                        "ref": base_ref,
                        "detail": blob_err,
                    }
                )
                continue
        if content_text is not None:
            found[path] = {
                "ref": base_ref,
                "sha": data.get("sha"),
                "content": content_text,
            }
    return found, gaps


def _fetch_failed_action_log(
    repo: str, action_run_id: str, check_name: str, runner: RunnerFn
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        proc = runner(
            ["gh", "run", "view", action_run_id, "-R", repo, "--log-failed"],
            30,
        )
    except subprocess.TimeoutExpired:
        return None, {
            "kind": "failed_log_timeout",
            "run_id": action_run_id,
            "check_run": check_name,
            "detail": "gh run view --log-failed timed out",
        }
    except OSError as exc:
        return None, {
            "kind": "failed_log_error",
            "run_id": action_run_id,
            "check_run": check_name,
            "detail": str(exc),
        }
    if proc.returncode != 0:
        return None, {
            "kind": "failed_log_unreadable",
            "run_id": action_run_id,
            "check_run": check_name,
            "detail": proc.stderr.strip() or f"exit {proc.returncode}",
        }
    log_text = proc.stdout
    return {
        "run_id": action_run_id,
        "check_run": check_name,
        "truncated": len(log_text) > MAX_LOG_CHARS,
        "log": log_text[:MAX_LOG_CHARS],
    }, None


def fetch_ci_context(
    repo: str, head_sha: str, runner: RunnerFn = _default_runner
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Paginate check-runs, fetch annotations, and fetch capped failing Actions logs."""
    runs: list[dict[str, Any]] = []
    annotations: list[dict[str, Any]] = []
    failed_logs: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    seen_action_run_ids: set[str] = set()

    page = 1
    while True:
        endpoint = f"repos/{repo}/commits/{head_sha}/check-runs?per_page=100&page={page}"
        data, err = _gh_json(["api", endpoint], runner)
        if err is not None:
            gaps.append({"kind": "check_runs_unreadable", "detail": err})
            break
        batch = data.get("check_runs") if isinstance(data, dict) else None
        if not isinstance(batch, list) or not batch:
            break
        runs.extend(batch)
        if len(batch) < 100:
            break
        page += 1

    summarized_runs: list[dict[str, Any]] = []
    for run in runs:
        run_id = run.get("id")
        name = str(run.get("name") or "")
        status = str(run.get("status") or "")
        conclusion = run.get("conclusion")
        output = run.get("output") if isinstance(run.get("output"), dict) else {}
        ann_count = int(output.get("annotations_count") or 0)
        summarized_runs.append(
            {
                "id": run_id,
                "name": name,
                "status": status,
                "conclusion": conclusion,
                "annotations_count": ann_count,
                "details_url": run.get("details_url") or run.get("html_url"),
            }
        )

        is_failing = isinstance(conclusion, str) and conclusion in FAILING_CONCLUSIONS
        if run_id is not None and (ann_count > 0 or is_failing):
            ann_data, ann_err = _gh_json(
                ["api", f"repos/{repo}/check-runs/{run_id}/annotations?per_page=100"],
                runner,
            )
            if ann_err is not None:
                gaps.append(
                    {
                        "kind": "check_annotations_unreadable",
                        "check_run": name,
                        "detail": ann_err,
                    }
                )
            elif isinstance(ann_data, list):
                for item in ann_data:
                    annotations.append(
                        {
                            "check_run": name,
                            "path": item.get("path"),
                            "start_line": item.get("start_line"),
                            "end_line": item.get("end_line"),
                            "annotation_level": item.get("annotation_level"),
                            "message": item.get("message"),
                        }
                    )

        if is_failing:
            url = str(run.get("details_url") or run.get("html_url") or "")
            match = ACTIONS_RUN_ID_RE.search(url)
            if match and match.group(1) not in seen_action_run_ids:
                action_run_id = match.group(1)
                seen_action_run_ids.add(action_run_id)
                log_entry, log_gap = _fetch_failed_action_log(
                    repo, action_run_id, name, runner
                )
                if log_entry is not None:
                    failed_logs.append(log_entry)
                if log_gap is not None:
                    gaps.append(log_gap)

    return {
        "check_runs": summarized_runs,
        "annotations": annotations,
        "failed_logs": failed_logs,
    }, gaps


def detect_last_reviewed_sha(
    pr_meta: dict[str, Any], runner: RunnerFn = _default_runner
) -> str | None:
    """Auto-detect the authenticated reviewer's latest submitted review commit_id."""
    user_data, err = _gh_json(["api", "user"], runner)
    if err is not None or not isinstance(user_data, dict):
        return None
    login = user_data.get("login")
    if not isinstance(login, str) or not login:
        return None
    reviews = pr_meta.get("reviews")
    if not isinstance(reviews, list):
        return None
    for review in reversed(reviews):
        if not isinstance(review, dict):
            continue
        author = review.get("author") or {}
        if author.get("login") != login:
            continue
        state = str(review.get("state") or "").upper()
        if state == "PENDING":
            continue
        commit = review.get("commit")
        sha = commit.get("oid") if isinstance(commit, dict) else review.get("commit_id")
        if isinstance(sha, str) and SHA_RE.match(sha):
            return sha
    return None


def compute_incremental_delta(
    repo: str,
    last_reviewed_sha: str | None,
    head_sha: str,
    pr_file_paths: set[str],
    runner: RunnerFn = _default_runner,
) -> dict[str, Any]:
    """Compute merge-safe incremental delta intersecting compare files with PR files."""
    if not last_reviewed_sha:
        return {
            "mode": "full",
            "last_reviewed_sha": None,
            "head_sha": head_sha,
            "delta_files": sorted(pr_file_paths),
            "excluded_merge_files": [],
        }
    if last_reviewed_sha == head_sha:
        return {
            "mode": "unchanged",
            "last_reviewed_sha": last_reviewed_sha,
            "head_sha": head_sha,
            "delta_files": [],
            "excluded_merge_files": [],
        }
    if not SHA_RE.match(last_reviewed_sha):
        return {
            "mode": "fallback_full",
            "reason": "invalid_last_reviewed_sha",
            "last_reviewed_sha": last_reviewed_sha,
            "head_sha": head_sha,
            "delta_files": sorted(pr_file_paths),
            "excluded_merge_files": [],
        }

    data, err = _gh_json(
        ["api", f"repos/{repo}/compare/{last_reviewed_sha}...{head_sha}"], runner
    )
    if err is not None or not isinstance(data, dict):
        return {
            "mode": "fallback_full",
            "reason": err or "compare_unavailable",
            "last_reviewed_sha": last_reviewed_sha,
            "head_sha": head_sha,
            "delta_files": sorted(pr_file_paths),
            "excluded_merge_files": [],
        }

    status = str(data.get("status") or "")
    if status not in ("ahead", "identical"):
        return {
            "mode": "fallback_full",
            "reason": f"compare_status_{status or 'unknown'}",
            "last_reviewed_sha": last_reviewed_sha,
            "head_sha": head_sha,
            "delta_files": sorted(pr_file_paths),
            "excluded_merge_files": [],
        }

    compare_files = [
        str(f.get("filename"))
        for f in (data.get("files") or [])
        if isinstance(f, dict) and f.get("filename")
    ]
    if len(compare_files) >= MAX_COMPARE_FILES:
        return {
            "mode": "fallback_full",
            "reason": "compare_files_cap_reached",
            "last_reviewed_sha": last_reviewed_sha,
            "head_sha": head_sha,
            "delta_files": sorted(pr_file_paths),
            "excluded_merge_files": [],
        }
    delta_files = sorted(path for path in compare_files if path in pr_file_paths)
    excluded_merge_files = sorted(
        path for path in compare_files if path not in pr_file_paths
    )
    return {
        "mode": "incremental",
        "compare_status": status,
        "last_reviewed_sha": last_reviewed_sha,
        "head_sha": head_sha,
        "delta_files": delta_files,
        "excluded_merge_files": excluded_merge_files,
    }


def _sanitize_pr_metadata(
    pr_meta: dict[str, Any],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Sanitize PR title, body, and comments and wrap them in XML data tags."""
    flags: list[dict[str, Any]] = []
    raw_title = str(pr_meta.get("title") or "")
    raw_body = str(pr_meta.get("body") or "")
    clean_title, title_flags = sanitize_untrusted_text(raw_title, "title")
    clean_body, body_flags = sanitize_untrusted_text(raw_body, "body")
    flags.extend(title_flags)
    flags.extend(body_flags)

    clean_comments: list[str] = []
    for idx, comment in enumerate(pr_meta.get("comments") or []):
        if not isinstance(comment, dict):
            continue
        c_body = str(comment.get("body") or "")
        cleaned, c_flags = sanitize_untrusted_text(c_body, f"comments[{idx}]")
        flags.extend(c_flags)
        clean_comments.append(cleaned)

    metadata_xml = {
        "title": wrap_untrusted_xml("untrusted_pr_title", clean_title),
        "body": wrap_untrusted_xml("untrusted_pr_body", clean_body),
        "comments": wrap_untrusted_xml(
            "untrusted_pr_comments", "\n---\n".join(clean_comments)
        ),
    }
    return metadata_xml, flags


def fetch_pr_metadata_xml(
    repo: str,
    pr: int,
    runner: RunnerFn = _default_runner,
) -> dict[str, Any]:
    """Fetch and sanitize PR title, body, and comments for post-diff reconciliation."""
    validate_repo(repo)
    validate_pr_number(pr)
    pr_meta, err = _gh_json(
        ["pr", "view", str(pr), "-R", repo, "--json", "title,body,comments"], runner
    )
    if err is not None or not isinstance(pr_meta, dict):
        raise TriageError(f"Failed to fetch PR metadata for {repo}#{pr}: {err}")
    metadata_xml, flags = _sanitize_pr_metadata(pr_meta)
    return {
        "repo": repo,
        "pr": pr,
        "security_flags": flags,
        "sanitized_metadata_xml": metadata_xml,
    }


def triage_pr(
    repo: str,
    pr: int,
    last_reviewed_sha: str | None = None,
    include_metadata: bool = False,
    runner: RunnerFn = _default_runner,
) -> dict[str, Any]:
    """Run full read-only PR triage and return a structured JSON-serializable dict."""
    validate_repo(repo)
    validate_pr_number(pr)

    pr_meta, err = _gh_json(
        ["pr", "view", str(pr), "-R", repo, "--json", PR_VIEW_FIELDS], runner
    )
    if err is not None or not isinstance(pr_meta, dict):
        raise TriageError(f"Failed to fetch PR metadata for {repo}#{pr}: {err}")

    head_sha = str(pr_meta.get("headRefOid") or "")
    base_ref = str(pr_meta.get("baseRefName") or "")

    files, verification_gaps = paginate_pr_files(repo, pr, runner=runner)

    buckets: dict[str, list[dict[str, Any]]] = {
        "high_risk": [],
        "core_logic": [],
        "tests": [],
        "mechanical_generated": [],
    }
    modified_guidance_files: list[str] = []
    non_generated_loc = 0
    non_generated_files = 0
    pr_file_paths: set[str] = set()

    for entry in files:
        path = str(entry.get("filename") or "")
        status = str(entry.get("status") or "")
        additions = int(entry.get("additions") or 0)
        deletions = int(entry.get("deletions") or 0)
        changes = int(entry.get("changes") or (additions + deletions))
        patch = entry.get("patch")

        pr_file_paths.add(path)
        bucket = classify_file(entry)
        guidance_flag = is_guidance_file(path)
        if guidance_flag:
            modified_guidance_files.append(path)

        if bucket != "mechanical_generated":
            non_generated_loc += additions + deletions
            non_generated_files += 1

        patch_missing = patch is None and not (status == "renamed" and changes == 0)
        if patch_missing:
            verification_gaps.append(
                {
                    "kind": "missing_or_truncated_patch",
                    "path": path,
                    "status": status,
                    "changes": changes,
                    "sha": entry.get("sha"),
                    "detail": "Patch omitted by GitHub API (binary, oversized, or truncated).",
                }
            )

        buckets[bucket].append(
            {
                "filename": path,
                "status": status,
                "additions": additions,
                "deletions": deletions,
                "changes": changes,
                "sha": entry.get("sha"),
                "is_guidance_file": guidance_flag,
                "has_patch": patch is not None,
            }
        )

    size_tier = compute_size_tier(non_generated_loc, non_generated_files)

    security_flags: list[dict[str, Any]] = []
    if modified_guidance_files:
        security_flags.append(
            {
                "kind": "modified_guidance_files",
                "files": sorted(modified_guidance_files),
            }
        )

    metadata_xml, metadata_flags = _sanitize_pr_metadata(pr_meta)
    security_flags.extend(metadata_flags)

    base_guidance, guidance_gaps = (
        fetch_base_guidance(repo, base_ref, runner=runner) if base_ref else ({}, [])
    )
    verification_gaps.extend(guidance_gaps)

    ci_context, ci_gaps = (
        fetch_ci_context(repo, head_sha, runner=runner)
        if head_sha
        else ({"check_runs": [], "annotations": [], "failed_logs": []}, [])
    )
    verification_gaps.extend(ci_gaps)

    effective_last_sha = last_reviewed_sha or detect_last_reviewed_sha(
        pr_meta, runner=runner
    )
    incremental = compute_incremental_delta(
        repo, effective_last_sha, head_sha, pr_file_paths, runner=runner
    )

    report: dict[str, Any] = {
        "repo": repo,
        "pr": pr,
        "head_ref_name": pr_meta.get("headRefName"),
        "head_sha": head_sha,
        "base_ref_name": base_ref,
        "is_draft": bool(pr_meta.get("isDraft")),
        "is_cross_repository": bool(pr_meta.get("isCrossRepository")),
        "author": (pr_meta.get("author") or {}).get("login"),
        "size_tier": size_tier,
        "metrics": {
            "total_files": len(files),
            "non_generated_files": non_generated_files,
            "non_generated_loc": non_generated_loc,
        },
        "files_by_bucket": buckets,
        "modified_guidance_files": sorted(modified_guidance_files),
        "base_guidance": {
            path: {"ref": info["ref"], "sha": info["sha"], "length": len(info["content"])}
            for path, info in base_guidance.items()
        },
        "security_flags": security_flags,
        "verification_gaps": verification_gaps,
        "incremental": incremental,
        "ci": ci_context,
    }
    if include_metadata:
        report["sanitized_metadata_xml"] = metadata_xml
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only deterministic PR triage helper for review-pr."
    )
    parser.add_argument("--repo", required=True, help="Target repository (owner/repo)")
    parser.add_argument("--pr", required=True, type=int, help="Pull request number")
    parser.add_argument(
        "--last-reviewed-sha",
        default=None,
        help="Optional prior reviewed commit SHA for merge-safe incremental delta",
    )
    metadata_group = parser.add_mutually_exclusive_group()
    metadata_group.add_argument(
        "--include-metadata",
        action="store_true",
        help="Include sanitized PR title, body, and comments XML in full triage output",
    )
    metadata_group.add_argument(
        "--metadata-only",
        action="store_true",
        help="Fetch only sanitized PR title, body, and comments XML (for post-diff reconciliation)",
    )
    parser.add_argument(
        "--format",
        choices=("json",),
        default="json",
        help="Output format (json)",
    )
    args = parser.parse_args(argv)
    try:
        if args.metadata_only:
            report = fetch_pr_metadata_xml(repo=args.repo, pr=args.pr)
        else:
            report = triage_pr(
                repo=args.repo,
                pr=args.pr,
                last_reviewed_sha=args.last_reviewed_sha,
                include_metadata=args.include_metadata,
            )
    except (ValueError, TriageError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
