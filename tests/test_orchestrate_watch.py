"""Unit tests for skills/orchestrate/scripts/watch.py (`ctl.py watch`)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "skills" / "orchestrate" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ctl  # noqa: E402
import watch  # noqa: E402
from archive import archive_stack  # noqa: E402
from paths import ControlPlaneError, stack_dir  # noqa: E402
from state import new_stack, save_stack  # noqa: E402

ENABLED = "2026-01-10T00:00:00Z"
BEFORE = "2026-01-09T00:00:00Z"
AFTER = "2026-01-11T00:00:00Z"
LATER = "2026-01-12T00:00:00Z"


class WatchTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.gh_calls: list[tuple[list[str], str]] = []
        self.prs: dict[tuple[str, int], Any] = {}
        watch.enable(self.home, now=ENABLED)

    def add_stack(
        self,
        name: str,
        *prs: Any,
        repo: str = "app",
        phase: str = "LAYERS",
        status: str = "RELEASED",
        blocked: str | None = None,
        checkout: bool = True,
        recorded: bool = True,
    ) -> Path:
        """Save a run with one layer per PR result: (state, closedAt), an exception, raw stdout, or None for no PR."""
        work = self.tmp / "src" / repo
        if checkout:
            (work / ".git").mkdir(parents=True, exist_ok=True)
        layers = []
        for i, result in enumerate(prs):
            pr = None if result is None else len(self.prs) + 1
            if pr is not None:
                self.prs[(str(work), pr)] = result
            layers.append({"index": i, "branch": f"feat/{name}-{i}", "scope": "", "pr": pr, "status": status})
        root = self.home / repo
        stack = new_stack(
            name, "main", git_common_dir=str(work / ".git") if recorded else None, phase=phase, layers=layers
        )
        stack["blocked"] = blocked
        save_stack(root, name, stack)
        return root

    def gh(self, args: list[str], cwd: str | Path) -> subprocess.CompletedProcess[str]:
        self.gh_calls.append((args, str(cwd)))
        result = self.prs[(str(cwd), int(args[2]))]
        if isinstance(result, Exception):
            raise result
        if isinstance(result, str):
            return subprocess.CompletedProcess(args, 0, result, "")
        state, closed_at = result
        if state == "ERROR":
            return subprocess.CompletedProcess(args, 1, "", "no access")
        payload = {"state": state, "url": f"https://example.com/{args[2]}", "closedAt": closed_at}
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")

    def scan(self) -> dict[str, Any]:
        return watch.scan(self.home, gh_runner=self.gh)

    def ready_names(self) -> list[str]:
        return [run["stack_name"] for run in self.scan()["ready"]]


class TestScanSelection(WatchTestCase):
    def test_newly_finished_runs_are_ready_oldest_close_first(self) -> None:
        self.add_stack("all-closed", ("CLOSED", LATER))
        self.add_stack("before-and-after", ("MERGED", BEFORE), ("MERGED", AFTER))
        self.add_stack("interrupted", ("MERGED", "2026-01-11T06:00:00Z"), phase="CLOSE_OUT")
        self.add_stack("mixed", ("MERGED", "2026-01-13T00:00:00Z"), ("CLOSED", AFTER))
        result = self.scan()
        self.assertEqual(
            [run["stack_name"] for run in result["ready"]],
            ["before-and-after", "interrupted", "all-closed", "mixed"],
        )
        self.assertEqual((result["status"], result["enabled_at"], result["unavailable"]), ("OK", ENABLED, []))

    def test_other_runs_are_not_ready(self) -> None:
        merged = ("MERGED", AFTER)
        self.add_stack("one-open", merged, ("OPEN", None), ("ERROR", None))
        self.add_stack("closed-before", ("MERGED", BEFORE))
        self.add_stack("closed-at-enable", ("MERGED", ENABLED))
        self.add_stack("pending", merged, status="PENDING")
        self.add_stack("active", merged, status="ACTIVE")
        self.add_stack("no-layers")
        self.add_stack("no-pr", merged, None)
        self.add_stack("is-blocked", merged, blocked="close_out_inventory_failed")
        self.add_stack("prepared", merged, phase="WAITING_CLOSE_OUT_APPROVAL")
        archive_stack(self.add_stack("archived", merged), "archived")
        root = self.add_stack("provisional", merged)
        stack_dir(root, "provisional").rename(root / "stacks" / ".start.x")
        invalid = stack_dir(self.add_stack("invalid", merged), "invalid") / "stack.json"
        invalid.write_text("{", encoding="utf-8")

        result = self.scan()
        self.assertEqual((result["ready"], result["unavailable"]), ([], []))
        looked_up = [int(args[2]) for args, _ in self.gh_calls]
        self.assertEqual(sorted(looked_up), [1, 2, 4, 5])

    def test_unreadable_runs_are_reported_without_hiding_others(self) -> None:
        merged = ("MERGED", AFTER)
        self.add_stack("fine", merged)
        self.add_stack("no-checkout-recorded", merged, recorded=False)
        self.add_stack("checkout-gone", merged, repo="gone", checkout=False)
        self.add_stack("gh-error", ("ERROR", None))
        self.add_stack("gh-timeout", subprocess.TimeoutExpired("gh", 30))
        self.add_stack("gh-missing", FileNotFoundError("gh"))
        self.add_stack("not-json", "oops")
        self.add_stack("not-an-object", "[]")
        self.add_stack("unknown-state", ("WEIRD", AFTER))
        self.add_stack("no-close-time", ("MERGED", None))

        result = self.scan()
        self.assertEqual([run["stack_name"] for run in result["ready"]], ["fine"])
        reasons = {run["stack_name"]: run["reason"] for run in result["unavailable"]}
        self.assertEqual(
            set(reasons),
            {
                "no-checkout-recorded",
                "checkout-gone",
                "gh-error",
                "gh-timeout",
                "gh-missing",
                "not-json",
                "not-an-object",
                "unknown-state",
                "no-close-time",
            },
        )
        self.assertIn("no access", reasons["gh-error"])
        self.assertIn("timed out", reasons["gh-timeout"])

    def test_same_name_in_two_repositories_keeps_each_location(self) -> None:
        for repo in ("app", "web"):
            self.add_stack("shared", ("MERGED", AFTER), repo=repo)
        ready = self.scan()["ready"]
        self.assertEqual(
            [(run["repo"], run["state_root"], run["worktree"]) for run in ready],
            [(repo, str(self.home / repo), str(self.tmp / "src" / repo)) for repo in ("app", "web")],
        )
        self.assertEqual(ready[0]["pr_states"], {"1": {"state": "MERGED", "url": "https://example.com/1"}})

    def test_scan_changes_no_file_and_only_views_pull_requests(self) -> None:
        self.add_stack("done", ("MERGED", AFTER))
        self.add_stack("open", ("OPEN", None))

        def snapshot() -> dict[str, bytes | None]:
            return {str(p): p.read_bytes() if p.is_file() else None for p in self.tmp.rglob("*")}

        before = snapshot()
        self.scan()
        self.assertEqual(snapshot(), before)
        for args, _ in self.gh_calls:
            self.assertEqual((args[:2], args[3:]), (["pr", "view"], ["--json", "state,url,closedAt"]))

    def test_default_runner_limits_each_lookup(self) -> None:
        self.add_stack("slow", ("MERGED", AFTER))
        with mock.patch.object(watch.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 30)) as run:
            result = watch.scan(self.home)
        self.assertEqual(run.call_args.kwargs["timeout"], 30)
        self.assertEqual([entry["stack_name"] for entry in result["unavailable"]], ["slow"])


class TestEnable(WatchTestCase):
    def test_enabling_again_drops_runs_finished_before_it(self) -> None:
        self.add_stack("done", ("MERGED", AFTER))
        self.assertEqual(self.ready_names(), ["done"])
        watch.enable(self.home, now=LATER)
        self.assertEqual(self.ready_names(), [])

    def test_scan_needs_a_valid_watch_file(self) -> None:
        path = self.home / watch.WATCH_FILE
        for content in (None, "{", "[]", "{}", '{"enabled_at": null}', '{"enabled_at": "soon"}'):
            with self.subTest(content=content):
                path.unlink(missing_ok=True)
                if content is not None:
                    path.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ControlPlaneError, "watch enable"):
                    self.scan()

    def test_commands_work_outside_a_git_repository(self) -> None:
        home = str(self.tmp / "fresh")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tmp)

        def run(*args: str) -> tuple[int, dict[str, Any]]:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = ctl.main([*args, "--home", home])
            return code, json.loads(out.getvalue())

        code, payload = run("watch", "scan")
        self.assertEqual((code, payload["status"]), (1, "ERROR"))
        self.assertIn("watch enable", payload["error"])
        self.assertEqual(run("--now", ENABLED, "watch", "enable"), (0, {"status": "OK", "enabled_at": ENABLED}))
        self.assertEqual(
            run("watch", "scan"), (0, {"status": "OK", "enabled_at": ENABLED, "ready": [], "unavailable": []})
        )


if __name__ == "__main__":
    unittest.main()
