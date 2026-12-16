import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "skills" / "write-prose" / "scripts" / "lint_prose.py"

_SPEC = importlib.util.spec_from_file_location("lint_prose", SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
lint_prose = importlib.util.module_from_spec(_SPEC)
sys.modules["lint_prose"] = lint_prose
_SPEC.loader.exec_module(lint_prose)


def _words(n: int) -> str:
    return " ".join(f"word{i}" for i in range(1, n + 1))


def _run_cli(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
    )


class ProfileHappyPathTest(unittest.TestCase):
    def test_clean_drafts_pass_for_all_profiles(self):
        samples = {
            "pr-handover": (
                "## Why\n"
                "Timeout retries dropped valid webhooks.\n\n"
                "## What\n"
                "- Raise the socket timeout to five seconds.\n"
                "- Log retry counts per endpoint.\n"
            ),
            "review-comment": (
                "This branch swallows `OSError` when the lock file is stale. "
                "Re-raise unexpected errors after removing the stale lock."
            ),
            "plan-rfc": (
                "# Cache Eviction\n\n"
                "Memory spikes after midnight. "
                "The worker currently holds every decoded payload in a process-local dictionary "
                "until the container restarts.\n\n"
                "Switch to an LRU cache capped at 256 entries. "
                "Evictions emit a single counter metric."
            ),
            "repo-doc": (
                "# Local Setup\n\n"
                "Install Python 3.9 or newer. "
                "Run the unit tests before opening a pull request so regressions show up early.\n"
            ),
            "short-msg": "Deploy finished. Metrics look steady after five minutes.",
        }
        for profile, text in samples.items():
            with self.subTest(profile=profile):
                proc = _run_cli("--profile", profile, stdin=text)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(proc.stdout, "")

    def test_long_clean_document_has_no_total_word_cap(self):
        # >500 words across 10 varied paragraphs (short + long sentences, <=5 sentences, <=120 words each).
        para_template = (
            "Short point. "
            "This medium sentence explains how the scheduler queues incoming jobs across workers. "
            "Look closer. "
            "When a worker exits unexpectedly, the coordinator reassigns unfinished tasks after checking "
            "the lease expiration timestamp in the shared store.\n\n"
        )
        text = "# Architecture Notes\n\n" + (para_template * 15)
        self.assertGreater(len(text.split()), 500)
        findings = lint_prose.lint_text(text, "plan-rfc")
        self.assertEqual(findings, [])


class StrippingAndLineNumbersTest(unittest.TestCase):
    def test_fenced_code_blocks_ignored_and_line_numbers_preserved(self):
        text = (
            "Short intro.\n"
            "```python\n"
            "# In this PR we make code clean, simple, and fast.\n"
            "# " + _words(45) + ".\n"
            "# missing/path/in_code.py\n"
            "```\n"
            "~~~\n"
            "In summary, this fenced tilde block is also ignored.\n"
            "~~~\n"
            "In summary, this line is line ten.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            findings = lint_prose.lint_text(text, "pr-handover", repo=Path(tmp))
        self.assertEqual([(f.line, f.rule_id) for f in findings], [(10, "ai-tell-summary-restatement")])

    def test_inline_code_and_urls_do_not_inflate_counts_or_split_sentences(self):
        # 25 prose words + multi-backtick inline code + URL with dots -> still <= 28 words for pr-handover.
        text = (
            "See https://example.com/v1.2.3/docs.html and ``a b c d e f g h i j`` "
            "plus `clean`, `simple`, and `fast` for " + _words(19) + "."
        )
        findings = lint_prose.lint_text(text, "pr-handover")
        self.assertEqual(findings, [])

    def test_markdown_link_keeps_label_and_strips_destination(self):
        text = "Read [the guide](https://example.com/a/b/c.html) before running."
        findings = lint_prose.lint_text(text, "short-msg")
        self.assertEqual(findings, [])


class SentenceLengthTest(unittest.TestCase):
    def test_exact_profile_ceilings_and_overflow(self):
        ceilings = {
            "pr-handover": 28,
            "short-msg": 28,
            "review-comment": 32,
            "plan-rfc": 35,
            "repo-doc": 35,
        }
        for profile, ceiling in ceilings.items():
            with self.subTest(profile=profile):
                exact = _words(ceiling) + "."
                self.assertEqual(lint_prose.lint_text(exact, profile), [])

                over = "Intro.\n\n" + _words(ceiling + 1) + "."
                findings = lint_prose.lint_text(over, profile)
                self.assertEqual([(f.line, f.rule_id) for f in findings], [(3, "sentence-length")])

    def test_abbreviations_and_versions_do_not_falsely_split(self):
        # Single sentence of 29 words containing e.g., i.e., and v1.2 should exceed pr-handover's 28-word cap.
        text = (
            "Update v1.2 settings, e.g. timeouts and retries, i.e. "
            + _words(20)
            + " now."
        )
        findings = lint_prose.lint_text(text, "pr-handover")
        self.assertEqual([(f.line, f.rule_id) for f in findings], [(1, "sentence-length")])

    def test_wrapped_multiline_sentence_reports_start_line(self):
        text = (
            "Short lead.\n\n"
            "> " + _words(15) + "\n"
            "> " + _words(16) + ".\n"
        )
        findings = lint_prose.lint_text(text, "pr-handover")
        self.assertEqual([(f.line, f.rule_id) for f in findings], [(3, "sentence-length")])

    def test_wrapped_list_item_continuation_checked_as_single_sentence(self):
        text = (
            "Intro.\n\n"
            "- " + _words(15) + "\n"
            "  " + _words(16) + ".\n"
        )
        findings = lint_prose.lint_text(text, "pr-handover")
        self.assertEqual([(f.line, f.rule_id) for f in findings], [(3, "sentence-length")])


class BurstinessTest(unittest.TestCase):
    def test_fewer_than_five_uniform_sentences_never_trigger(self):
        text = "\n\n".join(_words(10) + "." for _ in range(4))
        for profile in ("review-comment", "short-msg", "pr-handover"):
            with self.subTest(profile=profile):
                findings = lint_prose.lint_text(text, profile)
                self.assertEqual([f for f in findings if f.rule_id == "burstiness"], [])

    def test_five_uniform_sentences_trigger_burstiness(self):
        text = "\n\n".join(_words(10) + "." for _ in range(5))
        findings = lint_prose.lint_text(text, "plan-rfc")
        burst = [f for f in findings if f.rule_id == "burstiness"]
        self.assertTrue(burst)

    def test_low_cv_with_stdev_above_three_triggers_burstiness(self):
        # Lengths [20, 26, 20, 27, 21]: mean=22.8, stdev≈3.42 (>= 3.0), CV≈0.15 (< 0.20).
        sentences = [_words(n) + "." for n in (20, 26, 20, 27, 21)]
        text = "\n\n".join(sentences)
        findings = lint_prose.lint_text(text, "plan-rfc")
        burst = [f for f in findings if f.rule_id == "burstiness"]
        self.assertEqual(len(burst), 1)
        self.assertIn("CV=", burst[0].message)

    def test_four_consecutive_similar_sentences_flagged_once_per_run(self):
        # Overall stdev is high because of 3-word and 26-word bookends, but middle 4 sit in a 10-12 band.
        sentences = [
            _words(3) + ".",
            _words(26) + ".",
            _words(10) + ".",
            _words(11) + ".",
            _words(12) + ".",
            _words(10) + ".",
            _words(25) + ".",
        ]
        text = "\n\n".join(sentences)
        findings = lint_prose.lint_text(text, "plan-rfc")
        burst = [f for f in findings if f.rule_id == "burstiness"]
        self.assertEqual(len(burst), 1)
        # Sentences are separated by blank lines -> index 2 is on line 5.
        self.assertEqual(burst[0].line, 5)

    def test_varied_sentence_lengths_pass(self):
        sentences = [
            _words(3) + ".",
            _words(14) + ".",
            _words(6) + ".",
            _words(22) + ".",
            _words(4) + ".",
            _words(18) + ".",
        ]
        text = "\n\n".join(sentences)
        findings = lint_prose.lint_text(text, "plan-rfc")
        self.assertEqual(findings, [])


class ParagraphCadenceTest(unittest.TestCase):
    def test_paragraph_sentence_cap_per_profile(self):
        four_sentences = "One. Two words. Three words here. Four words are here."
        five_sentences = four_sentences + " Five words are right here."
        six_sentences = five_sentences + " Six words are right over here."

        for profile in ("pr-handover", "review-comment", "short-msg"):
            with self.subTest(profile=profile):
                self.assertEqual(
                    [f for f in lint_prose.lint_text(four_sentences, profile) if f.rule_id == "paragraph-cadence"],
                    [],
                )
                findings = lint_prose.lint_text(five_sentences, profile)
                cadence = [f for f in findings if f.rule_id == "paragraph-cadence"]
                self.assertEqual([(f.line, f.rule_id) for f in cadence], [(1, "paragraph-cadence")])

        for profile in ("plan-rfc", "repo-doc"):
            with self.subTest(profile=profile):
                self.assertEqual(
                    [f for f in lint_prose.lint_text(five_sentences, profile) if f.rule_id == "paragraph-cadence"],
                    [],
                )
                findings = lint_prose.lint_text(six_sentences, profile)
                cadence = [f for f in findings if f.rule_id == "paragraph-cadence"]
                self.assertEqual([(f.line, f.rule_id) for f in cadence], [(1, "paragraph-cadence")])

    def test_paragraph_word_cap_triggers_above_120_words(self):
        # 4 sentences of 31 words each = 124 words (> 120), each <= 35 words for plan-rfc.
        para = " ".join(_words(31) + "." for _ in range(4))
        findings = lint_prose.lint_text(para, "plan-rfc")
        cadence = [f for f in findings if f.rule_id == "paragraph-cadence"]
        self.assertEqual([(f.line, f.rule_id) for f in cadence], [(1, "paragraph-cadence")])

    def test_markdown_lists_exempt_from_paragraph_cadence(self):
        bullets = "\n".join(f"- {_words(18 + (i % 4) * 3)}." for i in range(8))
        numbered = "\n".join(f"{i + 1}. {_words(18 + (i % 4) * 3)}." for i in range(8))
        for text in (bullets, numbered):
            findings = lint_prose.lint_text(text, "pr-handover")
            self.assertEqual([f for f in findings if f.rule_id == "paragraph-cadence"], [])


class StructuralAiTellsTest(unittest.TestCase):
    def test_positive_detection_and_line_numbers(self):
        text = (
            "Good opening line.\n\n"
            "This change is not just a refactor, but a full rewrite.\n\n"
            "In this PR, we update the parser.\n\n"
            "The new layer is robust, scalable, and maintainable.\n\n"
            "- **Speed**: Runs fast.\n"
            "- **Safety**: Checks inputs.\n"
            "- **Clarity**: Emits line numbers.\n\n"
            "In summary, everything works now.\n"
        )
        findings = lint_prose.lint_text(text, "plan-rfc")
        by_rule = {f.rule_id: f.line for f in findings}
        self.assertEqual(by_rule.get("ai-tell-binary-contrast"), 3)
        self.assertEqual(by_rule.get("ai-tell-throat-clearing"), 5)
        self.assertEqual(by_rule.get("ai-tell-rule-of-three"), 7)
        self.assertEqual(by_rule.get("ai-tell-bold-bullet-wall"), 9)
        self.assertEqual(by_rule.get("ai-tell-summary-restatement"), 13)

    def test_binary_contrast_second_pattern(self):
        text = "It's not a timeout issue, it's a DNS failure."
        findings = lint_prose.lint_text(text, "review-comment")
        self.assertEqual([(f.line, f.rule_id) for f in findings], [(1, "ai-tell-binary-contrast")])

    def test_false_positive_guards(self):
        text = (
            "The parser is not fast, but it stays predictable.\n\n"
            "The pipeline will parse, validate, and emit findings.\n\n"
            "Flags accept `clean`, `simple`, and `fast` modes.\n\n"
            "- **First**: Two bold bullets are fine.\n"
            "- **Second**: Still under the wall threshold.\n"
        )
        findings = lint_prose.lint_text(text, "plan-rfc")
        ai_tells = [f for f in findings if f.rule_id.startswith("ai-tell-")]
        self.assertEqual(ai_tells, [])

    def test_wrapped_bold_bullet_wall_detected_without_spurious_burstiness(self):
        text = (
            "- **Speed**: Runs fast across all\n"
            "  supported platforms.\n"
            "- **Safety**: Checks every untrusted\n"
            "  input path carefully.\n"
            "- **Clarity**: Emits line numbers for\n"
            "  each finding.\n"
        )
        findings = lint_prose.lint_text(text, "plan-rfc")
        self.assertEqual([(f.line, f.rule_id) for f in findings], [(1, "ai-tell-bold-bullet-wall")])


class RepoPathValidationTest(unittest.TestCase):
    def test_existing_and_missing_repo_paths_and_skips(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "docs").mkdir()
            (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "README.md").write_text("# Repo\n", encoding="utf-8")

            text = (
                "Check `src/app.py:42`, `README.md#section`, and [guide](docs/guide.md#intro).\n"
                "Skip https://example.com/missing.py, `#local-anchor`, `/etc/hosts`, `~/notes.md`, "
                "`--repo`, `tests/*.py`, `<path/to/file>`, `{var}/x.py`, and `cfg.name`.\n"
                "Missing backtick path `src/missing.py:10` and link [bad](docs/nope.md).\n"
                "```sh\n"
                "cat src/fenced_missing.py\n"
                "```\n"
            )
            findings = lint_prose.lint_text(text, "plan-rfc", repo=repo)
            repo_findings = [f for f in findings if f.rule_id == "missing-repo-path"]
            self.assertEqual(len(repo_findings), 2)
            self.assertTrue(all(f.line == 3 for f in repo_findings))
            messages = " ".join(f.message for f in repo_findings)
            self.assertIn("src/missing.py", messages)
            self.assertIn("docs/nope.md", messages)

    def test_path_traversal_escape_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            # Create a real file outside repo to ensure traversal is still rejected.
            (base / "outside.txt").write_text("secret\n", encoding="utf-8")

            text = "Avoid `../outside.txt` and [escape](../../etc/passwd).\n"
            findings = lint_prose.lint_text(text, "plan-rfc", repo=repo)
            repo_findings = [f for f in findings if f.rule_id == "missing-repo-path"]
            self.assertEqual(len(repo_findings), 2)
            self.assertTrue(all("escapes repository root" in f.message for f in repo_findings))

    def test_embedded_nul_byte_in_repo_path_reports_invalid_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            text = "Check `src/bad\x00.py` and [link](docs/bad\x00.md).\n"
            findings = lint_prose.lint_text(text, "plan-rfc", repo=repo)
            repo_findings = [f for f in findings if f.rule_id == "missing-repo-path"]
            self.assertEqual(len(repo_findings), 2)
            self.assertTrue(all(f.line == 1 for f in repo_findings))
            self.assertTrue(all("Invalid repository path" in f.message for f in repo_findings))


class CliAndExitCodeTest(unittest.TestCase):
    def test_file_and_stdin_output_format_and_exit_codes(self):
        bad_text = "In summary, this fails.\n"
        with tempfile.TemporaryDirectory() as tmp:
            draft = Path(tmp) / "draft.md"
            draft.write_text(bad_text, encoding="utf-8")

            proc_file = _run_cli("--profile", "short-msg", str(draft))
            self.assertEqual(proc_file.returncode, 1)
            self.assertIn(f"{draft}:1: [ai-tell-summary-restatement]", proc_file.stdout)

            proc_stdin_omit = _run_cli("--profile", "short-msg", stdin=bad_text)
            self.assertEqual(proc_stdin_omit.returncode, 1)
            self.assertIn("<stdin>:1: [ai-tell-summary-restatement]", proc_stdin_omit.stdout)

            proc_stdin_dash = _run_cli("--profile", "short-msg", "-", stdin=bad_text)
            self.assertEqual(proc_stdin_dash.returncode, 1)
            self.assertIn("<stdin>:1: [ai-tell-summary-restatement]", proc_stdin_dash.stdout)

    def test_cli_error_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_file = Path(tmp) / "does-not-exist.md"
            not_a_dir = Path(tmp) / "file.txt"
            not_a_dir.write_text("hi\n", encoding="utf-8")

            proc_missing = _run_cli("--profile", "short-msg", str(missing_file))
            self.assertEqual(proc_missing.returncode, 2)
            self.assertTrue(proc_missing.stderr)

            proc_bad_profile = _run_cli("--profile", "unknown-profile", stdin="hi\n")
            self.assertEqual(proc_bad_profile.returncode, 2)

            proc_bad_repo = _run_cli("--profile", "short-msg", "--repo", str(not_a_dir), stdin="hi\n")
            self.assertEqual(proc_bad_repo.returncode, 2)
            self.assertTrue(proc_bad_repo.stderr)

            proc_missing_repo = _run_cli(
                "--profile", "short-msg", "--repo", str(Path(tmp) / "nope"), stdin="hi\n"
            )
            self.assertEqual(proc_missing_repo.returncode, 2)
            self.assertTrue(proc_missing_repo.stderr)


if __name__ == "__main__":
    unittest.main()
