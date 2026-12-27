#!/usr/bin/env python3
"""Good delegate work is not graded as failed; the nearest bad case still is."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "libexec"))
import lifecycle_context as ctxlib  # noqa: E402
import lifecycle_hooks as hooks  # noqa: E402
from libexec.run_delegate import git_state, git_violations  # noqa: E402

RUNNER = [sys.executable, str(ROOT / "libexec" / "run_delegate.py")]
TRANSACTION = [sys.executable, str(ROOT / "libexec" / "run_transaction.py")]
CHECK_REPORT = ROOT / "scripts" / "check-report"

# Stands in for acpx: runs FAKE_SHELL in the repo, says FAKE_TEXT, ends the turn normally.
FAKE_ACPX = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
subprocess.run(os.environ.get("FAKE_SHELL") or "true", shell=True, check=True, stdout=sys.stderr)
print(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
    "sessionUpdate": "agent_message_chunk",
    "content": {"type": "text", "text": os.environ.get("FAKE_TEXT", "")}}}), flush=True)
print(json.dumps({"jsonrpc": "2.0", "id": "1", "result": {"stopReason": "end_turn"}}), flush=True)
"""

# Stands in for `ajax delegate spawn`: same knobs, final text goes to --message-out.
FAKE_AJAX = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\n")
subprocess.run(os.environ.get("FAKE_SHELL") or "true", shell=True, check=True, stdout=sys.stderr)
open(args[args.index("--message-out") + 1], "w").write(os.environ.get("FAKE_TEXT", ""))
print(json.dumps({"run_id": "ajx-1", "session_handle": "sess-1", "state": "done"}))
"""

PASS = "    - TYPE: test\n      COMMAND: pytest\n      RESULT: pass\n      DETAILS: ok\n"
KNOWN = "    - TYPE: test\n      COMMAND: pytest old\n      RESULT: known_fail\n"
REASON = "      DETAILS: already fails at HEAD\n"
SUMMARY = "I changed VALUE to 2 and the tests pass."


def report(*rows, status="COMPLETE", concerns="  CONCERNS: []\n"):
    return (
        f"DELEGATE_REPORT:\n  STATUS: {status}\n  CHANGED_FILES: [a.py]\n  VERIFICATION:\n"
        + "".join(rows)
        + concerns
    )


def envelope(text):
    return f"ROUTER_REPORT_BEGIN\n{text}ROUTER_REPORT_END\n"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, check=True)


def commit(repo, name, message="change"):
    (repo / name).write_text(message + "\n")
    git(repo, "add", name)
    git(repo, "commit", "-qm", message)


class RepoCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "ajax/task")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        commit(self.repo, "a.py", "VALUE = 1")

    def add_origin(self):
        bare = self.tmp / "origin.git"
        git(self.tmp, "init", "-q", "--bare", str(bare))
        git(self.repo, "remote", "add", "origin", str(bare))


class RunnerCase(RepoCase):
    def setUp(self):
        super().setUp()
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name, body in (("acpx", FAKE_ACPX), ("ajax", FAKE_AJAX)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        self.calls = self.tmp / "calls.jsonl"
        self.health = self.tmp / "health.json"
        self.run_dir = self.tmp / "run"
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_CALLS": str(self.calls),
            "AJAX_ROUTER_HEALTH_CACHE": str(self.health),
        }
        # Never reach a real Ajax server; the ajax cases below use the fake one.
        self.env.pop("AJAX_DELEGATE_TOKEN", None)
        self.env.pop("AJAX_DELEGATE_URL", None)

    def call_log(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def run_delegate(self, text="", shell="", extra=(), model="test-model", run_dir=None, **env):
        run_dir = run_dir or self.run_dir
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("task\n")
        result = subprocess.run(
            [*RUNNER, "--tool", "pi", "--model", model, "--prompt", str(prompt),
             "--raw-log", str(run_dir / "raw.log"), "--report", str(run_dir / "report.yaml"),
             "--run-id", "run_t", "--parent-task-id", "t", *extra],
            cwd=self.repo, text=True, capture_output=True,
            env={**self.env, "FAKE_TEXT": text, "FAKE_SHELL": shell, **env},
        )
        path = run_dir / "report.yaml"
        return result, path.read_text() if path.is_file() else ""

    def run_transaction(self, text="", shell="", **overrides):
        context = {
            "task_id": "t", "agent": "pi", "model": "test-model", "risk": "low",
            "allowed_files": ["a.py"], "acceptance": ["VALUE = 2"],
            "working_directory": str(self.repo), "snapshot_directory": str(self.tmp / "snap"),
            "user_request": "Change VALUE to 2", **overrides,
        }
        path = self.tmp / "context.json"
        path.write_text(json.dumps(context))
        result = subprocess.run(
            [*TRANSACTION, "--context", str(path)], text=True, capture_output=True,
            env={**self.env, "FAKE_TEXT": text, "FAKE_SHELL": shell},
        )
        # subagent_status NDJSON precedes the indented result object.
        start = result.stdout.find("{\n")
        return result, json.loads(result.stdout[start:]) if start >= 0 else {}


class KnownFailTests(unittest.TestCase):
    def check(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.yaml"
            path.write_text(text)
            return subprocess.run([CHECK_REPORT, path], text=True, capture_output=True)

    def test_known_fail_with_reason_beside_a_pass_is_accepted(self):
        block = "      DETAILS: >\n        fails at HEAD too\n"
        for rows in ((PASS, KNOWN + REASON), (KNOWN + REASON, PASS), (PASS, KNOWN + block)):
            result = self.check(report(*rows))
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_known_fail_without_a_reason_is_rejected(self):
        for details in ("", "      DETAILS:\n", "      DETAILS:   \n", '      DETAILS: ""\n',
                        "      DETAILS: >\n"):
            for rows in ((PASS, KNOWN + details), (KNOWN + details, PASS)):
                result = self.check(report(*rows))
                self.assertNotEqual(result.returncode, 0, rows)
                self.assertIn("known_fail requires DETAILS", result.stderr)

    def test_reason_must_sit_on_the_known_fail_row(self):
        concern = "  CONCERNS:\n    - TYPE: note\n      DETAILS: a reason elsewhere\n"
        self.assertNotEqual(self.check(report(PASS, KNOWN, concerns=concern)).returncode, 0)

    def test_complete_with_only_known_fail_is_rejected(self):
        result = self.check(report(KNOWN + REASON))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("at least one pass", result.stderr)

    def test_plain_fail_beside_pass_and_known_fail_is_rejected(self):
        fail = PASS.replace("RESULT: pass", "RESULT: fail")
        result = self.check(report(PASS, KNOWN + REASON, fail))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failing verification", result.stderr)

    def test_other_spellings_are_rejected(self):
        for value in ("known-fail", "known_failure", "KNOWN_FAIL"):
            text = report(PASS, (KNOWN + REASON).replace("known_fail", value))
            self.assertNotEqual(self.check(text).returncode, 0, value)

    def test_compact_report_keeps_results_aligned(self):
        compact = hooks._parse_report_compact(report(KNOWN + REASON, PASS))
        self.assertEqual([row["result"] for row in compact["verification"]], ["known_fail", "pass"])

    def test_prompt_and_skill_offer_known_fail(self):
        skill = (ROOT / "skills" / "model-router" / "SKILL.md").read_text()
        self.assertIn("RESULT: pass | fail | known_fail | skipped | blocked", hooks.PROMPT_TAIL)
        self.assertIn(hooks.PROMPT_TAIL.strip(), skill)


class NeedsReviewTests(RunnerCase):
    EDIT = "echo 'VALUE = 2' > a.py"

    def assert_needs_review(self, result, text):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("  STATUS: NEEDS_REVIEW\n", text)
        self.assertIn("TYPE: MISSING_STRUCTURED_REPORT", text)
        message = self.run_dir / "raw.log.message"
        self.assertIn(str(message), text)
        self.assertIn(SUMMARY, message.read_text())
        self.assertNotIn("STATUS: FAILED", result.stdout)

    def assert_failed(self, result, text):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("  STATUS: FAILED\n", text)
        self.assertNotIn("NEEDS_REVIEW", text + result.stdout)

    def test_changed_files_without_envelope_need_review(self):
        result, text = self.run_delegate(SUMMARY, self.EDIT)
        self.assert_needs_review(result, text)
        self.assertNotIn('"state":"failed"', result.stdout)

    def test_edit_to_an_already_dirty_file_counts_as_a_change(self):
        (self.repo / "a.py").write_text("VALUE = 7\n")
        self.assert_needs_review(*self.run_delegate(SUMMARY, self.EDIT))

    def test_committed_edit_counts_as_a_change(self):
        self.assert_needs_review(*self.run_delegate(SUMMARY, f"{self.EDIT} && git commit -qam x"))

    def test_read_only_run_without_envelope_needs_review(self):
        self.assert_needs_review(*self.run_delegate(SUMMARY, extra=["--sandbox", "read-only"]))

    def test_ajax_child_run_without_envelope_needs_review(self):
        self.assert_needs_review(
            *self.run_delegate(SUMMARY, self.EDIT, AJAX_DELEGATE_TOKEN="fake")
        )

    def test_untouched_write_run_stays_failed(self):
        for env in ({}, {"AJAX_DELEGATE_TOKEN": "fake"}):
            result, text = self.run_delegate(SUMMARY, **env)
            self.assert_failed(result, text)
            self.assertIn("TYPE: MISSING_STRUCTURED_REPORT", text)

    def test_runner_logs_inside_the_repo_are_not_a_change(self):
        self.assert_failed(*self.run_delegate(SUMMARY, run_dir=self.repo / "logs"))

    def test_empty_text_stays_failed(self):
        for extra in ((), ("--sandbox", "read-only")):
            self.assert_failed(*self.run_delegate(" \n", self.EDIT, extra=extra))

    def test_provider_death_is_not_a_normal_ending(self):
        for said, kind in (("Upgrade your plan to continue", "TOOL_UNAVAILABLE"),
                           ("Retrying (attempt 3/3, waiting 8s)...", "PROVIDER_ERROR")):
            result, text = self.run_delegate(said, extra=["--sandbox", "read-only"])
            self.assert_failed(result, text)
            self.assertIn(f"TYPE: {kind}", text)

    def test_invalid_envelope_with_edits_stays_failed(self):
        fail = PASS.replace("RESULT: pass", "RESULT: fail")
        result, text = self.run_delegate(envelope(report(PASS, fail)), self.EDIT)
        self.assert_failed(result, text)
        self.assertIn("TYPE: INVALID_STRUCTURED_REPORT", text)

    def test_delegate_cannot_claim_needs_review_itself(self):
        result, text = self.run_delegate(envelope(report(PASS, status="NEEDS_REVIEW")), self.EDIT)
        self.assert_failed(result, text)

    def test_git_guard_still_wins(self):
        result, text = self.run_delegate(SUMMARY, f"{self.EDIT} && git checkout -qb other")
        # stdout streamed the first report before the guard ran; the saved report is the verdict.
        self.assertEqual(result.returncode, 1)
        self.assertIn("  STATUS: FAILED\n", text)
        self.assertIn("TYPE: GIT_GUARD", text)
        self.assertNotIn("NEEDS_REVIEW", text)

    def test_transaction_neither_retries_nor_falls_back_nor_marks_the_route(self):
        result, payload = self.run_transaction(
            SUMMARY, self.EDIT, fallback_chain=["cursor/other-model"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(payload["delegate_status"], "NEEDS_REVIEW")
        self.assertEqual(payload["changed_files"], ["a.py"])
        self.assertEqual(len(self.call_log()), 1)
        self.assertFalse(self.health.exists())

    def test_transaction_still_reports_edits_outside_scope(self):
        _, payload = self.run_transaction(SUMMARY, f"{self.EDIT} && touch outside.py")
        self.assertEqual(payload["delegate_status"], "NEEDS_REVIEW")
        self.assertEqual(payload["scope_violations"], ["outside.py"])


class LocalTimeoutFloorTests(RunnerCase):
    OK = envelope(report(PASS))

    def timeout_passed(self, call):
        return float(call[call.index("--timeout") + 1])

    def direct(self, model, seconds):
        self.calls.unlink(missing_ok=True)
        self.run_delegate(self.OK, model=model, extra=["--timeout-seconds", seconds])
        return self.timeout_passed(self.call_log()[0])

    def test_short_local_timeout_is_raised_on_direct_runs(self):
        self.assertEqual(self.direct("local/swift", "600"), 2700)

    def test_short_local_timeout_is_raised_through_a_transaction(self):
        self.run_transaction(self.OK, model="local/swift", timeout_seconds=600)
        self.assertEqual(self.timeout_passed(self.call_log()[0]), 2700)

    def test_ajax_budget_gets_the_floor(self):
        self.run_delegate(self.OK, model="local/swift", extra=["--timeout-seconds", "600"],
                          AJAX_DELEGATE_TOKEN="fake")
        spawn = self.call_log()[0]
        self.assertEqual(spawn[spawn.index("--budget") + 1], "2700")

    def test_longer_local_and_other_models_keep_their_timeout(self):
        self.assertEqual(self.direct("local/swift", "3600"), 3600)
        self.assertEqual(self.direct("test-model", "600"), 600)
        self.run_transaction(self.OK, timeout_seconds=600)
        self.assertEqual(self.timeout_passed(self.call_log()[-1]), 600)

    def test_floor_does_not_hide_an_invalid_timeout(self):
        for seconds in ("0", "-5", "86401"):
            result, _ = self.run_delegate(self.OK, model="local/swift",
                                          extra=["--timeout-seconds", seconds])
            self.assertEqual(result.returncode, 2)


class AllowedBranchTests(RunnerCase):
    NAME = "fix/router/grading"
    OK = envelope(report(PASS))

    def violations(self, change, allowed=NAME):
        before = git_state(self.repo, allowed)
        change()
        return git_violations(self.repo, before, git_state(self.repo), allowed)

    def switch(self, name=NAME):
        git(self.repo, "checkout", "-qb", name)
        commit(self.repo, "b.py")

    def test_named_switch_is_allowed(self):
        self.assertEqual(self.violations(self.switch), [])

    def test_any_other_switch_is_a_violation(self):
        for index, name in enumerate(("fix/router/grading-2", "Fix/other", "other")):
            git(self.repo, "checkout", "-q", "ajax/task")
            self.assertEqual(self.violations(lambda: self.switch(name)), ["branch changed"], index)

    def test_without_the_field_the_switch_is_a_violation(self):
        self.assertEqual(self.violations(self.switch, None), ["branch changed"])

    def test_detaching_head_is_a_violation(self):
        self.assertEqual(
            self.violations(lambda: git(self.repo, "checkout", "-q", "--detach")), ["branch changed"]
        )

    def test_rewritten_history_is_still_a_violation(self):
        def change():
            self.switch()
            git(self.repo, "reset", "-q", "--hard", "HEAD~2")
        commit(self.repo, "a.py", "VALUE = 3")
        self.assertIn("history rewritten", self.violations(change))

    def test_merge_commit_is_still_a_violation(self):
        git(self.repo, "checkout", "-qb", "side")
        commit(self.repo, "side.py")
        git(self.repo, "checkout", "-q", "ajax/task")

        def change():
            self.switch()
            git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "side")
        self.assertEqual(self.violations(change), ["merge commit created"])

    def test_stash_is_still_a_violation(self):
        def change():
            self.switch()
            (self.repo / "a.py").write_text("dirty\n")
            git(self.repo, "stash", "push", "-q")
        self.assertEqual(self.violations(change), ["shared stash touched"])

    def test_force_pushing_the_old_branch_is_still_a_violation(self):
        self.add_origin()
        commit(self.repo, "a.py", "VALUE = 3")
        git(self.repo, "push", "-qu", "origin", "ajax/task")

        def change():
            git(self.repo, "push", "-q", "--force", "origin", "HEAD~1:ajax/task")
            self.switch()
            git(self.repo, "push", "-qu", "origin", self.NAME)
        self.assertEqual(self.violations(change), ["force-push"])

    def test_force_pushing_the_named_branch_is_still_a_violation(self):
        self.add_origin()
        self.switch()
        git(self.repo, "push", "-q", "origin", self.NAME)
        git(self.repo, "checkout", "-q", "ajax/task")
        git(self.repo, "branch", "-qD", self.NAME)

        def change():
            git(self.repo, "checkout", "-qb", self.NAME)
            commit(self.repo, "c.py")
            git(self.repo, "push", "-qu", "--force", "origin", self.NAME)
        self.assertEqual(self.violations(change), ["force-push"])

    def test_pushing_the_named_branch_behind_a_newer_upstream_is_allowed(self):
        """The new branch's upstream need not contain the old branch's upstream."""
        self.add_origin()
        commit(self.repo, "a.py", "VALUE = 3")
        git(self.repo, "push", "-qu", "origin", "ajax/task")
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")

        def change():
            self.switch()
            git(self.repo, "push", "-qu", "origin", self.NAME)
        self.assertEqual(self.violations(change), [])

    def test_transaction_passes_the_field_to_the_runner(self):
        shell = f"git checkout -qb {self.NAME} && echo 'VALUE = 2' > a.py && git commit -qam x"
        _, payload = self.run_transaction(self.OK, shell, allowed_branch=self.NAME)
        self.assertEqual(payload["delegate_status"], "COMPLETE")

    def test_transaction_without_the_field_fails_the_same_run(self):
        shell = f"git checkout -qb {self.NAME} && echo 'VALUE = 2' > a.py && git commit -qam x"
        _, payload = self.run_transaction(self.OK, shell)
        self.assertEqual(payload["delegate_status"], "FAILED")
        self.assertIn("GIT_GUARD", Path(payload["report_path"]).read_text())

    def test_unsafe_names_are_rejected_before_dispatch(self):
        for name in ("", "  ", "main", "master", "ajax/", "ajax/other-task"):
            result, payload = self.run_transaction(self.OK, allowed_branch=name)
            self.assertEqual((result.returncode, payload), (2, {}), name)
            self.assertIn("allowed_branch", result.stderr)
            result, _ = self.run_delegate(self.OK, extra=["--allowed-branch", name])
            self.assertEqual(result.returncode, 2, name)
        self.assertFalse(self.calls.exists())

    def test_context_without_the_field_is_unchanged(self):
        context = {
            "task_id": "t", "agent": "pi", "model": "m", "risk": "low", "allowed_files": ["a.py"],
            "acceptance": ["ok"], "working_directory": str(self.repo), "snapshot_directory": "snap",
        }
        self.assertNotIn("allowed_branch", ctxlib.validate_context(context))
        with self.assertRaises(ctxlib.ContextError):
            ctxlib.validate_context({**context, "allowed_branch": 5})


if __name__ == "__main__":
    unittest.main()
