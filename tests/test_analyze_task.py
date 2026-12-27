#!/usr/bin/env python3
"""analyze-task CLI output: execution block, SCOPE/VERIFY mapping, sensor fallback."""

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec"))

import semantic  # noqa: E402
from semantic import run_analyze_task  # noqa: E402
from semantic.analyzer import DisabledSemanticAnalyzer  # noqa: E402
from semantic.schema import RouteDecision  # noqa: E402


def _sensor(route: str, confidence: float) -> RouteDecision:
    other = "CURSOR" if route != "CURSOR" else "DEEPSEEK"
    return RouteDecision(
        route=route,
        probabilities={route: confidence, other: max(0.0, 1 - confidence)},
        complexity=3,
        ambiguity=2,
        confidence=confidence,
    )


class AnalyzeTaskTests(unittest.TestCase):
    def test_deterministic_execution_when_sensor_disabled(self):
        output = run_analyze_task(
            {"task": "update readme"}, analyzer=DisabledSemanticAnalyzer()
        )
        execution = output["execution"]
        self.assertEqual(execution["AGENT"], "pi")
        self.assertEqual(execution["MODEL"], "local/current")
        self.assertIn("RISK", execution)
        self.assertIn("REASON", execution)
        self.assertIn("FALLBACK", execution)
        self.assertEqual(output["explanation"]["analysis_source"], "disabled")
        self.assertTrue(output["explanation"]["fallback_used"])

    def test_sensor_decision_does_not_override_qwen(self):
        with mock.patch(
            "semantic.analyze_with_fallback",
            return_value=(_sensor("OPUS", 0.85), None, "sensor"),
        ):
            output = run_analyze_task(
                {"task": "design new billing subsystem"},
                analyzer=DisabledSemanticAnalyzer(),
            )
        execution = output["execution"]
        self.assertEqual(execution["AGENT"], "pi")
        self.assertEqual(execution["MODEL"], "local/current")
        self.assertEqual(output["explanation"]["selected_route"], "QWEN")
        self.assertEqual(output["decision"]["rule_id"], "R-QWEN")

    def test_hard_override_skips_sensor(self):
        output = run_analyze_task(
            {"task": "use codex for this", "user_asked_codex": True},
            analyzer=DisabledSemanticAnalyzer(),
        )
        self.assertEqual(output["execution"]["MODEL"], "gpt-6-astra")
        self.assertEqual(
            output["explanation"]["analysis_source"], "skipped_hard_override"
        )
        self.assertEqual(output["decision"]["rule_id"], "R-CODEX")

    def test_single_eligible_skips_sensor(self):
        output = run_analyze_task(
            {
                "task": "fix typo",
                "changed_file_count": 1,
                "diff_line_count": 5,
                "unavailable_routes": ["DEEPSEEK", "QWEN", "HAIKU", "CODEX", "OPUS"],
            },
            analyzer=DisabledSemanticAnalyzer(),
        )
        self.assertEqual(output["execution"]["MODEL"], "composer-2.5")
        self.assertEqual(
            output["explanation"]["analysis_source"], "skipped_single_eligible"
        )

    def test_scope_from_known_subsystem(self):
        output = run_analyze_task(
            {"task": "fix login bug", "known_subsystem": "billing"},
            analyzer=DisabledSemanticAnalyzer(),
        )
        self.assertIn("SCOPE", output["execution"])
        self.assertIn("billing", output["execution"]["SCOPE"])

    def test_verify_uses_test_command_when_provided(self):
        output = run_analyze_task(
            {"task": "fix bug", "test_command": "python3 -m unittest tests.test_auth"},
            analyzer=DisabledSemanticAnalyzer(),
        )
        self.assertEqual(
            output["execution"]["VERIFY"],
            ["python3 -m unittest tests.test_auth"],
        )

    def test_verify_frontend_visual(self):
        output = run_analyze_task(
            {
                "task": "update login page styles",
                "changed_files": ["src/login.tsx"],
            },
            analyzer=DisabledSemanticAnalyzer(),
        )
        self.assertTrue(
            any(
                "visual" in item.lower() or "browser" in item.lower()
                for item in output["execution"]["VERIFY"]
            ),
            output["execution"]["VERIFY"],
        )

    def test_omit_empty_scope_and_verify(self):
        output = run_analyze_task(
            {"task": "fix typo in readme"}, analyzer=DisabledSemanticAnalyzer()
        )
        self.assertNotIn("SCOPE", output["execution"])
        self.assertNotIn("VERIFY", output["execution"])

    def test_run_analyze_task_returns_execution_json(self):
        output = run_analyze_task(
            {"task": "docs tweak", "changed_files": ["README.md"]},
            analyzer=DisabledSemanticAnalyzer(),
        )
        self.assertIn("execution", output)
        self.assertIn("decision", output)
        self.assertIn("explanation", output)
        self.assertIn("AGENT", output["execution"])
        self.assertIn("MODEL", output["execution"])

    def test_skill_documents_analyze_task_before_execution(self):
        skill = (ROOT / "skills" / "model-router" / "SKILL.md").read_text()
        self.assertIn("scripts/analyze-task", skill)
        self.assertIn("before emitting `EXECUTION`", skill)
        self.assertIn("Skip `analyze-task` for `R-PARENT`", skill)
        self.assertIn("Do **not** call `analyze-task` from", skill)

    def _cli_execution(self, down=frozenset(), **payload):
        stdin = io.StringIO(json.dumps({"user_request": "fix typo", **payload}))
        with (
            mock.patch.object(semantic, "_known_down_routes", return_value=set(down)),
            mock.patch("sys.stdin", stdin),
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            self.assertEqual(semantic.analyze_task_main(["--execution"]), 0)
        return json.loads(stdout.getvalue())

    def test_local_reason_says_wait_when_busy(self):
        reason = self._cli_execution()["REASON"]
        self.assertIn("runs up to 3 at once, wait if busy", reason)
        self.assertIn("FALLBACK only if it is down", reason)

    def test_cli_never_falls_back_to_haiku(self):
        deepseek = "opencode-go/deepseek-v4.1-flash"
        self.assertEqual(
            self._cli_execution()["FALLBACK_CHAIN"], [f"pi/{deepseek}", "cursor/composer-2.5"]
        )
        self.assertEqual(self._cli_execution({"QWEN"})["MODEL"], deepseek)
        self.assertEqual(self._cli_execution({"QWEN", "DEEPSEEK"})["AGENT"], "cursor")
        explicit = self._cli_execution(explicit_model="claude-haiku-5-5")
        self.assertEqual(explicit["AGENT"], "claude")

    def test_cli_never_falls_back_to_codex(self):
        execution = self._cli_execution({"QWEN", "CURSOR"}, user_request="fix auth token bypass")
        self.assertEqual(execution["RISK"], "high")
        self.assertNotEqual(execution["AGENT"], "codex")


if __name__ == "__main__":
    unittest.main()
