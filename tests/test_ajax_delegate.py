#!/usr/bin/env python3
"""Inside Ajax, run-delegate runs the delegate through `ajax delegate spawn`."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec"))
import lifecycle_context as ctxlib
import lifecycle_hooks as hooks

# Run this checkout's runner directly: scripts/ may be symlinked to another install.
RUNNER = [sys.executable, str(ROOT / "libexec" / "run_delegate.py")]

# Logs argv; on spawn prints one run row, writes FAKE_MESSAGE to --message-out, exits FAKE_EXIT.
FAKE_AJAX = r"""#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps(["ajax", *sys.argv[1:]]) + "\n")
if sys.argv[2] == "spawn":
    args = sys.argv[1:]
    if os.environ.get("FAKE_OLD_AJAX") and ("--budget" in args or "--access" in args):
        print("ajax: error: unrecognized arguments: --budget", file=sys.stderr)
        sys.exit(2)
    open(args[args.index("--message-out") + 1], "w").write(os.environ.get("FAKE_MESSAGE", ""))
    print(json.dumps({"run_id": "ajx-1", "session_handle": "sess-1", "state": "done"}))
    sys.exit(int(os.environ["FAKE_EXIT"]))
"""

# Stands in for acpx so a fallback is visible without running a real harness.
FAKE_ACPX = r"""#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps(["acpx"]) + "\n")
sys.exit(1)
"""

REPORT_MESSAGE = """Done.
ROUTER_REPORT_BEGIN
DELEGATE_REPORT:
  STATUS: COMPLETE
  CHANGED_FILES: [src/example.py]
  VERIFICATION:
    - TYPE: test
      COMMAND: true
      RESULT: pass
      DETAILS: ok
  CONCERNS: []
ROUTER_REPORT_END
"""


class AjaxDelegateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name, body in (("ajax", FAKE_AJAX), ("acpx", FAKE_ACPX)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        self.calls = self.tmp / "calls.jsonl"
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "AJAX_DELEGATE_TOKEN": "tok",
            "FAKE_CALLS": str(self.calls),
            "AJAX_ROUTER_HEALTH_CACHE": str(self.tmp / "health.json"),
        }
        repo = self.tmp / "repo"
        repo.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "t@e.com"], ["config", "user.name", "T"]):
            subprocess.run(["git", *args], cwd=repo, check=True)
        (repo / "a.py").write_text("VALUE = 1\n")
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "fixture"], cwd=repo, check=True)
        self.repo = repo
        self.run_dir = self.tmp / "run"
        self.prompt = self.tmp / "prompt.txt"
        self.prompt.write_text("Change VALUE to 2\n")

    def call_log(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def run_delegate(self, exit_code, message="", extra=(), timeout="30", **env):
        merged = {**self.env, "FAKE_EXIT": str(exit_code), "FAKE_MESSAGE": message, **env}
        merged = {k: v for k, v in merged.items() if v is not None}
        result = subprocess.run(
            [*RUNNER, "--tool", "pi", "--model", "test-model", "--prompt", str(self.prompt),
             "--raw-log", str(self.run_dir / "raw.log"), "--report", str(self.run_dir / "report.yaml"),
             "--timeout-seconds", timeout, "--run-id", "run_t", "--parent-task-id", "t",
             "--risk", "low", "--scope", "a.py", "--scope", "b.py", *extra],
            cwd=self.repo, env=merged, text=True, capture_output=True,
        )
        report = self.run_dir / "report.yaml"
        return result, report.read_text() if report.is_file() else ""

    def test_exit_0_parses_report_and_records_run(self):
        result, report = self.run_delegate(0, REPORT_MESSAGE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("STATUS: COMPLETE", report)
        spawn = self.call_log()[0]
        self.assertEqual(spawn[:3], ["ajax", "delegate", "spawn"])
        self.assertEqual(spawn[spawn.index("--harness") + 1], "pi")
        self.assertEqual(spawn[spawn.index("--budget") + 1], "30")
        self.assertEqual(spawn[spawn.index("--timeout") + 1], "120")
        self.assertNotIn("--access", spawn)
        self.assertEqual([spawn[i + 1] for i, a in enumerate(spawn) if a == "--scope"], ["a.py", "b.py"])
        self.assertIn("--wait", spawn)
        self.assertEqual(
            json.loads(spawn[spawn.index("--routing") + 1]),
            {"task_id": "t", "risk": "low", "run_id": "run_t"},
        )
        self.assertNotIn(["acpx"], self.call_log())
        self.assertIn("ajx-1", (self.run_dir / "raw.log").read_text())
        self.assertEqual(
            json.loads((self.run_dir / "ajax_run.json").read_text()),
            {"run_id": "ajx-1", "session_handle": "sess-1"},
        )

    def test_read_only_sandbox_passes_access(self):
        self.run_delegate(0, REPORT_MESSAGE, extra=["--sandbox", "read-only"])
        spawn = self.call_log()[0]
        self.assertEqual(spawn[spawn.index("--access") + 1], "read-only")

    def test_budget_is_integer_in_range_and_below_client_timeout(self):
        for timeout, budget in (("0.4", 1), ("90.2", 91), ("86400", 86400)):
            self.calls.unlink(missing_ok=True)
            self.run_delegate(0, REPORT_MESSAGE, timeout=timeout)
            spawn = self.call_log()[0]
            self.assertEqual(int(spawn[spawn.index("--budget") + 1]), budget)
            self.assertGreater(float(spawn[spawn.index("--timeout") + 1]), budget)

    def test_old_ajax_retries_once_without_new_flags(self):
        result, report = self.run_delegate(
            0, REPORT_MESSAGE, extra=["--sandbox", "read-only"], FAKE_OLD_AJAX="1"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("STATUS: COMPLETE", report)
        first, second = self.call_log()
        self.assertIn("--budget", first)
        self.assertIn("--access", first)
        self.assertNotIn("--budget", second)
        self.assertNotIn("--access", second)
        self.assertEqual(second[second.index("--timeout") + 1], "30")

    def test_exit_1_fails_with_detail(self):
        result, report = self.run_delegate(1, "harness crashed: boom")
        self.assertEqual(result.returncode, 1)
        self.assertIn("STATUS: FAILED", report)
        self.assertIn("TYPE: DELEGATE_FAILED", report)
        self.assertIn("harness crashed: boom", report)

    def test_exit_1_server_down(self):
        _, report = self.run_delegate(1, "local model server went down mid-run")
        self.assertIn("TYPE: SERVER_DOWN", report)

    def test_exit_1_quota_is_tool_unavailable(self):
        _, report = self.run_delegate(1, "error: You exceeded your current quota")
        self.assertIn("TYPE: TOOL_UNAVAILABLE", report)

    def test_exit_124_cancels_and_times_out(self):
        result, report = self.run_delegate(124)
        self.assertEqual(result.returncode, 124)
        self.assertIn("TYPE: TIMEOUT", report)
        self.assertEqual(self.call_log()[-1], ["ajax", "delegate", "cancel", "ajx-1"])

    def test_exit_3_falls_back_to_acpx(self):
        self.run_delegate(3)
        self.assertEqual([c[0] for c in self.call_log()], ["ajax", "acpx"])

    def test_no_token_uses_acpx_unchanged(self):
        self.run_delegate(0, REPORT_MESSAGE, AJAX_DELEGATE_TOKEN=None)
        self.assertEqual(self.call_log(), [["acpx"]])
        self.assertFalse((self.run_dir / "ajax_run.json").exists())

    def test_git_guard_fails_ajax_run_that_switches_branch(self):
        subprocess.run(["git", "checkout", "-qb", "side"], cwd=self.repo, check=True)
        script = self.tmp / "bin" / "ajax"
        script.write_text(FAKE_AJAX.replace(
            'if sys.argv[2] == "spawn":',
            'import subprocess\nif sys.argv[2] == "spawn":\n    subprocess.run(["git", "checkout", "-q", "-"])',
        ))
        result, report = self.run_delegate(0, REPORT_MESSAGE)
        self.assertEqual(result.returncode, 1)
        self.assertIn("TYPE: GIT_GUARD", report)

    def test_lifecycle_passes_scope_and_records_ajax_run(self):
        snap = self.tmp / "snap"
        ctx = ctxlib.validate_context({
            "task_id": "task-1", "agent": "pi", "tool": "pi", "model": "test-model",
            "risk": "low", "allowed_files": ["a.py"], "acceptance": ["VALUE = 2"],
            "working_directory": str(self.repo), "snapshot_directory": str(snap),
            "user_request": "Change VALUE to 2",
        })
        real_popen = subprocess.Popen

        def popen(command, *args, **kwargs):
            if str(command[0]).endswith("run-delegate"):
                command = [*RUNNER, *command[1:]]
            return real_popen(command, *args, **kwargs)

        env = {**self.env, "FAKE_EXIT": "0", "FAKE_MESSAGE": REPORT_MESSAGE}
        with mock.patch.dict(os.environ, env), \
                mock.patch("lifecycle_hooks.subprocess.Popen", side_effect=popen):
            ctx = hooks.before_execute(ctx)
            ctx = hooks.snapshot(ctx)
            ctx = hooks.execute(ctx)
        self.assertEqual(ctx["artifacts"]["ajax_run"], {"run_id": "ajx-1", "session_handle": "sess-1"})
        self.assertIn("STATUS: COMPLETE", Path(ctx["artifacts"]["report_path"]).read_text())
        spawn = self.call_log()[0]
        self.assertEqual(spawn[spawn.index("--scope") + 1], "a.py")
        self.assertEqual(json.loads(spawn[spawn.index("--routing") + 1])["risk"], "low")


if __name__ == "__main__":
    unittest.main()
