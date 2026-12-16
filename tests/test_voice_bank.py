import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "skills" / "write-prose" / "scripts" / "voice_bank.py"

_SPEC = importlib.util.spec_from_file_location("voice_bank", SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
voice_bank = importlib.util.module_from_spec(_SPEC)
sys.modules["voice_bank"] = voice_bank
_SPEC.loader.exec_module(voice_bank)


def _run_cli(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
    )


class AllowlistAndPathSafetyTest(unittest.TestCase):
    def test_all_five_valid_profiles_resolve_inside_voice_dir(self):
        expected_profiles = {"pr-handover", "review-comment", "plan-rfc", "repo-doc", "short-msg"}
        self.assertEqual(voice_bank.PROFILES, expected_profiles)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for profile in sorted(expected_profiles):
                with self.subTest(profile=profile):
                    resolved = voice_bank.resolve_voice_path(profile, base)
                    self.assertEqual(resolved, base.resolve() / f"{profile}.md")

    def test_invalid_profiles_rejected_in_api_and_cli(self):
        invalid_profiles = ["../evil", "/etc/passwd", "pr-handover.md", "unknown", ""]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for profile in invalid_profiles:
                with self.subTest(profile=profile):
                    with self.assertRaises(voice_bank.InvalidProfileError):
                        voice_bank.resolve_voice_path(profile, base)
                    proc = _run_cli("select", "--profile", profile, "--voice-dir", str(base))
                    self.assertEqual(proc.returncode, 2)
                    self.assertEqual(proc.stdout, "")

    def test_symlink_escaping_voice_dir_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            voice_dir = root / "voice"
            voice_dir.mkdir()
            outside = root / "outside.md"
            outside.write_text("do not touch\n", encoding="utf-8")

            escape_link = voice_dir / "pr-handover.md"
            escape_link.symlink_to(outside)

            with self.assertRaises(voice_bank.InvalidProfileError):
                voice_bank.resolve_voice_path("pr-handover", voice_dir)

            dangling_link = voice_dir / "short-msg.md"
            dangling_link.symlink_to(root / "nonexistent.md")
            with self.assertRaises(voice_bank.InvalidProfileError):
                voice_bank.resolve_voice_path("short-msg", voice_dir)


class SchemaRoundTripAndSelectionTest(unittest.TestCase):
    def test_exemplar_and_edit_round_trip_losslessly(self):
        exemplar_text = (
            "## Why\n"
            "Retry storms hid the first timeout.\n\n"
            "## What\n"
            "- Bound backoff to five seconds.\n"
            "```markdown\n"
            "## Exemplar: literal example inside code fence\n"
            "```\n"
            "~~~text\n"
            "## Edit: also ignored inside tilde fence\n"
            "~~~"
        )
        edit_before = "In this PR, we fix retries.\n\nIt is not just faster, but safer."
        edit_after = "Bound webhook retries to five seconds.\n\nFailed attempts log one counter."

        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            voice_bank.save_exemplar(
                "pr-handover",
                "concise-pr",
                exemplar_text,
                source="calibration",
                saved="2026-04-01",
                voice_dir=voice_dir,
            )
            voice_bank.save_edit(
                "pr-handover",
                "cut-opener",
                edit_before,
                edit_after,
                saved="2026-04-02",
                voice_dir=voice_dir,
            )

            entries = voice_bank.load_entries("pr-handover", voice_dir, strict=True)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0].kind, "exemplar")
            self.assertEqual(entries[0].label, "concise-pr")
            self.assertEqual(entries[0].saved, "2026-04-01")
            self.assertEqual(entries[0].source, "calibration")
            self.assertEqual(entries[0].text, exemplar_text)

            self.assertEqual(entries[1].kind, "edit")
            self.assertEqual(entries[1].label, "cut-opener")
            self.assertEqual(entries[1].saved, "2026-04-02")
            self.assertEqual(entries[1].source, "edit")
            self.assertEqual(entries[1].before, edit_before)
            self.assertEqual(entries[1].after, edit_after)

    def test_select_orders_newest_first_and_breaks_same_date_ties_by_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            voice_bank.save_exemplar("short-msg", "oldest", "First.", saved="2026-03-01", voice_dir=voice_dir)
            voice_bank.save_exemplar("short-msg", "tie-a", "Second.", saved="2026-03-05", voice_dir=voice_dir)
            voice_bank.save_exemplar("short-msg", "tie-b", "Third.", saved="2026-03-05", voice_dir=voice_dir)
            voice_bank.save_exemplar("short-msg", "newest", "Fourth.", saved="2026-03-10", voice_dir=voice_dir)

            top3 = voice_bank.select_entries("short-msg", voice_dir=voice_dir)
            self.assertEqual([e.label for e in top3], ["newest", "tie-b", "tie-a"])

            top2 = voice_bank.select_entries("short-msg", limit=2, voice_dir=voice_dir)
            self.assertEqual([e.label for e in top2], ["newest", "tie-b"])

    def test_select_returns_fewer_when_fewer_exist_and_empty_when_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            self.assertEqual(voice_bank.select_entries("repo-doc", voice_dir=voice_dir), [])
            self.assertEqual(voice_bank.render_selected_entries([]), "")

            voice_bank.save_exemplar("repo-doc", "only-one", "Install Python 3.9+.", saved="2026-04-01", voice_dir=voice_dir)
            selected = voice_bank.select_entries("repo-doc", voice_dir=voice_dir)
            self.assertEqual([e.label for e in selected], ["only-one"])


class RetentionCapTest(unittest.TestCase):
    def test_twelve_entries_retained_and_overflow_prunes_oldest(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            for idx in range(1, 13):
                voice_bank.save_exemplar(
                    "plan-rfc",
                    f"entry-{idx:02d}",
                    f"Proposal number {idx}.",
                    saved=f"2026-01-{idx:02d}",
                    voice_dir=voice_dir,
                )
            twelve = voice_bank.load_entries("plan-rfc", voice_dir, strict=True)
            self.assertEqual(len(twelve), 12)
            self.assertEqual([e.label for e in twelve], [f"entry-{i:02d}" for i in range(1, 13)])

            for idx in range(13, 16):
                voice_bank.save_exemplar(
                    "plan-rfc",
                    f"entry-{idx:02d}",
                    f"Proposal number {idx}.",
                    saved=f"2026-01-{idx:02d}",
                    voice_dir=voice_dir,
                )
            pruned = voice_bank.load_entries("plan-rfc", voice_dir, strict=True)
            self.assertEqual(len(pruned), 12)
            self.assertEqual([e.label for e in pruned], [f"entry-{i:02d}" for i in range(4, 16)])


class MalformedAndMissingHandlingTest(unittest.TestCase):
    def test_missing_dir_and_file_fall_back_silently_without_creating_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_dir = Path(tmp) / "does-not-exist"
            proc = _run_cli("select", "--profile", "pr-handover", "--voice-dir", str(missing_dir))
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "")
            self.assertFalse(missing_dir.exists())

    def test_malformed_files_fall_back_on_select_and_refuse_on_save(self):
        malformed_cases: dict[str, bytes] = {
            "wrong-header": b"# Voice Bank: short-msg\n\n## Exemplar: x\n<!-- saved: 2026-04-01 | source: calibration -->\nHi.\n",
            "corrupt-meta": b"# Voice Bank: pr-handover\n\n## Exemplar: x\n<!-- bad metadata -->\nHi.\n",
            "invalid-date": b"# Voice Bank: pr-handover\n\n## Exemplar: x\n<!-- saved: 2026-02-30 | source: calibration -->\nHi.\n",
            "edit-missing-after": (
                b"# Voice Bank: pr-handover\n\n## Edit: x\n"
                b"<!-- saved: 2026-04-01 | source: edit -->\n\nBefore:\n> old\n"
            ),
            "leading-garbage": b"# Voice Bank: pr-handover\n\nstray text\n",
            "trailing-garbage-in-edit": (
                b"# Voice Bank: pr-handover\n\n## Edit: x\n"
                b"<!-- saved: 2026-04-01 | source: edit -->\n\nBefore:\n> old\n\nAfter:\n> new\n\nstray\n"
            ),
            "unclosed-fence": (
                b"# Voice Bank: pr-handover\n\n## Exemplar: x\n"
                b"<!-- saved: 2026-04-01 | source: calibration -->\n\n```python\nx = 1\n"
            ),
            "invalid-utf8": b"\xff\xfe\xfd",
        }
        for name, raw_bytes in malformed_cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                voice_dir = Path(tmp)
                target = voice_dir / "pr-handover.md"
                target.write_bytes(raw_bytes)

                sel = _run_cli("select", "--profile", "pr-handover", "--voice-dir", str(voice_dir))
                self.assertEqual(sel.returncode, 0, sel.stderr)
                self.assertEqual(sel.stdout, "")

                save = _run_cli(
                    "save-exemplar",
                    "--profile",
                    "pr-handover",
                    "--label",
                    "new-entry",
                    "--voice-dir",
                    str(voice_dir),
                    stdin="Fresh exemplar text.",
                )
                self.assertEqual(save.returncode, 1)
                self.assertNotEqual(save.stderr.strip(), "")
                self.assertEqual(target.read_bytes(), raw_bytes)

    def test_empty_or_whitespace_file_initializes_on_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            target = voice_dir / "review-comment.md"
            target.write_text("   \n\n  ", encoding="utf-8")

            self.assertEqual(voice_bank.select_entries("review-comment", voice_dir=voice_dir), [])
            voice_bank.save_exemplar(
                "review-comment",
                "first",
                "Re-raise unexpected errors after removing the stale lock.",
                saved="2026-04-05",
                voice_dir=voice_dir,
            )
            content = target.read_text(encoding="utf-8")
            self.assertTrue(content.startswith("# Voice Bank: review-comment\n"))
            entries = voice_bank.load_entries("review-comment", voice_dir, strict=True)
            self.assertEqual(len(entries), 1)


class SecretRefusalTest(unittest.TestCase):
    def test_refuses_secrets_across_all_fields_without_echoing_value(self):
        secret_samples = [
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA",
            "ghp_1234567890abcdef1234567890abcdef1234",
            "github_pat_11ABCDEFG_0123456789abcdefghijklm",
            "sk-1234567890abcdef1234567890abcdef",
            "sk-ant-api03-1234567890abcdef123456",
            "AKIAIOSFODNN7EXAMPLE",
            "-".join(["xoxb", "123456789012", "123456789012", "abcdefghijklmnop"]),
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
            "Authorization: Bearer supersecrettokenvalue12345",
            "password=mySuperSecretPassword99",
            "https://deployuser:s3cr3tPass@git.example.com/org/repo.git",
        ]
        for secret in secret_samples:
            with self.subTest(secret=secret[:16]), tempfile.TemporaryDirectory() as tmp:
                voice_dir = Path(tmp)
                proc = _run_cli(
                    "save-exemplar",
                    "--profile",
                    "short-msg",
                    "--label",
                    "leak-test",
                    "--voice-dir",
                    str(voice_dir),
                    stdin=f"Draft containing {secret} here.",
                )
                self.assertEqual(proc.returncode, 1)
                self.assertNotIn(secret, proc.stderr)
                self.assertFalse((voice_dir / "short-msg.md").exists())

        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            secret = "ghp_1234567890abcdef1234567890abcdef1234"
            with self.assertRaises(voice_bank.SecretDetectedError) as ctx:
                voice_bank.save_exemplar("short-msg", f"label {secret}", "Safe body.", voice_dir=voice_dir)
            self.assertNotIn(secret, str(ctx.exception))

            with self.assertRaises(voice_bank.SecretDetectedError) as ctx_before:
                voice_bank.save_edit("short-msg", "edit-1", f"Use {secret}", "Clean text.", voice_dir=voice_dir)
            self.assertNotIn(secret, str(ctx_before.exception))

            with self.assertRaises(voice_bank.SecretDetectedError) as ctx_after:
                voice_bank.save_edit("short-msg", "edit-2", "Clean text.", f"Use {secret}", voice_dir=voice_dir)
            self.assertNotIn(secret, str(ctx_after.exception))

    def test_benign_prose_mentioning_token_or_password_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            voice_bank.save_exemplar(
                "review-comment",
                "benign-security-note",
                "Rotate the expired session token before retrying. Never log the user password.",
                saved="2026-04-06",
                voice_dir=voice_dir,
            )
            entries = voice_bank.load_entries("review-comment", voice_dir, strict=True)
            self.assertEqual(len(entries), 1)


class AtomicWriteTest(unittest.TestCase):
    def test_normal_save_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            voice_bank.save_exemplar("short-msg", "clean", "Deploy finished.", saved="2026-04-01", voice_dir=voice_dir)
            files = sorted(p.name for p in voice_dir.iterdir())
            self.assertEqual(files, ["short-msg.md"])

    def test_failed_replace_preserves_existing_file_and_cleans_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)
            path = voice_bank.save_exemplar(
                "short-msg", "initial", "Initial entry.", saved="2026-04-01", voice_dir=voice_dir
            )
            original_content = path.read_text(encoding="utf-8")

            with mock.patch.object(os, "replace", side_effect=OSError("simulated disk error")):
                with self.assertRaises(OSError):
                    voice_bank.save_exemplar(
                        "short-msg", "second", "Second entry.", saved="2026-04-02", voice_dir=voice_dir
                    )

            self.assertEqual(path.read_text(encoding="utf-8"), original_content)
            leftovers = [p.name for p in voice_dir.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])


class CliContractTest(unittest.TestCase):
    def test_save_exemplar_via_stdin_dash_and_file_and_select(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp) / "voice"
            input_file = Path(tmp) / "sample.md"
            input_file.write_text("File-backed exemplar.\n", encoding="utf-8")

            p1 = _run_cli(
                "save-exemplar",
                "--profile",
                "short-msg",
                "--label",
                "from-stdin-omitted",
                "--date",
                "2026-04-01",
                "--voice-dir",
                str(voice_dir),
                stdin="Omitted stdin exemplar.\n",
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)

            p2 = _run_cli(
                "save-exemplar",
                "--profile",
                "short-msg",
                "--label",
                "from-stdin-dash",
                "--source",
                "edit",
                "--date",
                "2026-04-02",
                "--voice-dir",
                str(voice_dir),
                "-",
                stdin="Dash stdin exemplar.\n",
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)

            p3 = _run_cli(
                "save-exemplar",
                "--profile",
                "short-msg",
                "--label",
                "from-file",
                "--date",
                "2026-04-03",
                "--voice-dir",
                str(voice_dir),
                str(input_file),
            )
            self.assertEqual(p3.returncode, 0, p3.stderr)

            sel = _run_cli(
                "select",
                "--profile",
                "short-msg",
                "--limit",
                "2",
                "--voice-dir",
                str(voice_dir),
            )
            self.assertEqual(sel.returncode, 0, sel.stderr)
            self.assertIn("## Exemplar: from-file", sel.stdout)
            self.assertIn("## Exemplar: from-stdin-dash", sel.stdout)
            self.assertNotIn("## Exemplar: from-stdin-omitted", sel.stdout)

    def test_save_edit_flags_and_at_handle_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp) / "voice"
            before_file = Path(tmp) / "before.txt"
            after_file = Path(tmp) / "after.txt"
            before_file.write_text("@alice please consider updating this check.\n", encoding="utf-8")
            after_file.write_text("@alice this check drops empty inputs; guard before indexing.\n", encoding="utf-8")

            p1 = _run_cli(
                "save-edit",
                "--profile",
                "review-comment",
                "--label",
                "inline-handle",
                "--before",
                "@bob maybe rename this?",
                "--after",
                "@bob rename `x` to `retry_delay` so units are clear.",
                "--date",
                "2026-04-01",
                "--voice-dir",
                str(voice_dir),
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)

            p2 = _run_cli(
                "save-edit",
                "--profile",
                "review-comment",
                "--label",
                "file-handle",
                "--before-file",
                str(before_file),
                "--after-file",
                str(after_file),
                "--date",
                "2026-04-02",
                "--voice-dir",
                str(voice_dir),
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)

            entries = voice_bank.load_entries("review-comment", voice_dir, strict=True)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0].before, "@bob maybe rename this?")
            self.assertEqual(entries[1].after, "@alice this check drops empty inputs; guard before indexing.")

    def test_cli_rejects_invalid_inputs_and_header_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice_dir = Path(tmp)

            empty_ex = _run_cli(
                "save-exemplar",
                "--profile",
                "short-msg",
                "--label",
                "empty",
                "--voice-dir",
                str(voice_dir),
                stdin="   \n",
            )
            self.assertEqual(empty_ex.returncode, 1)

            empty_edit = _run_cli(
                "save-edit",
                "--profile",
                "short-msg",
                "--label",
                "empty-edit",
                "--before",
                "   ",
                "--after",
                "ok",
                "--voice-dir",
                str(voice_dir),
            )
            self.assertEqual(empty_edit.returncode, 1)

            bad_date = _run_cli(
                "save-exemplar",
                "--profile",
                "short-msg",
                "--label",
                "bad-date",
                "--date",
                "2026-02-30",
                "--voice-dir",
                str(voice_dir),
                stdin="Valid text.",
            )
            self.assertEqual(bad_date.returncode, 2)

            bad_limit = _run_cli(
                "select",
                "--profile",
                "short-msg",
                "--limit",
                "0",
                "--voice-dir",
                str(voice_dir),
            )
            self.assertEqual(bad_limit.returncode, 2)

            injection = _run_cli(
                "save-exemplar",
                "--profile",
                "pr-handover",
                "--label",
                "inject",
                "--voice-dir",
                str(voice_dir),
                stdin="Normal line.\n## Exemplar: spoofed\n<!-- saved: 2026-04-01 | source: calibration -->\nSpoof.",
            )
            self.assertEqual(injection.returncode, 1)

            multiline_label = _run_cli(
                "save-exemplar",
                "--profile",
                "short-msg",
                "--label",
                "line1\nline2",
                "--voice-dir",
                str(voice_dir),
                stdin="Valid text.",
            )
            self.assertEqual(multiline_label.returncode, 1)

            unclosed_fence = _run_cli(
                "save-exemplar",
                "--profile",
                "pr-handover",
                "--label",
                "unclosed",
                "--voice-dir",
                str(voice_dir),
                stdin="Example:\n```python\nx = 1\n",
            )
            self.assertEqual(unclosed_fence.returncode, 1)
            self.assertIn("unclosed", unclosed_fence.stderr.lower())
            self.assertFalse((voice_dir / "pr-handover.md").exists())

            with self.assertRaises(voice_bank.InvalidContentError):
                voice_bank.save_exemplar(
                    "pr-handover",
                    "unclosed-tilde",
                    "Example:\n~~~text\nstill open",
                    saved="2026-04-01",
                    voice_dir=voice_dir,
                )

            missing_file = _run_cli(
                "save-exemplar",
                "--profile",
                "short-msg",
                "--label",
                "missing",
                "--voice-dir",
                str(voice_dir),
                str(Path(tmp) / "missing.md"),
            )
            self.assertEqual(missing_file.returncode, 2)


if __name__ == "__main__":
    unittest.main()
