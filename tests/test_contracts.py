#!/usr/bin/env python3
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CHECK_CONTRACTS = ROOT / "scripts" / "check-contracts"
ROUTER = ROOT / "skills/model-router" / "SKILL.md"

MODEL_IDS = (
    "claude-opus-4-8",
    "gpt-7",
    "gemini-3-pro",
    "deepseek-v5",
    "opencode-go/kimi",
    "gpt-6-astra",
    "claude-haiku-5-5",
    "composer-2.5",
    "deepseek-v4.1-flash",
    "local/current",
    "qwen3-coder",
)

BASE_URLS = (
    "http://example.com",
    "https://api.example.com/v1",
    "localhost:8080",
    "127.0.0.1:18000",
)

DELETED_SCRIPTS = (
    "run-delegate",
    "run-transaction",
    "delegate-snapshot",
    "delegate-delta",
    "check-report",
    "extract-report",
    "analyze-task",
    "check-routes",
    "router-log",
    "router-log-summary",
    "setup-gliner",
)


class ContractTests(unittest.TestCase):
    def test_real_repo_passes_check_contracts(self):
        result = subprocess.run(
            [CHECK_CONTRACTS], text=True, capture_output=True, cwd=ROOT
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("contract checks passed", result.stdout)

    def test_deleted_directories_absent(self):
        for name in (
            "claude-delegate",
            "codex-delegate",
            "cursor-delegate",
            "pi-delegate",
        ):
            self.assertFalse((ROOT / "skills" / name).exists(), name)
        self.assertFalse((ROOT / "libexec").exists())
        self.assertFalse((ROOT / "config").exists())

    def _run_in_temp_root(self, skill_text):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp) / "repo"
            tmp_root.mkdir()
            skill_dir = tmp_root / "skills" / "model-router"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(skill_text)
            scripts = tmp_root / "scripts"
            scripts.mkdir()
            shutil.copy2(CHECK_CONTRACTS, scripts / "check-contracts")
            result = subprocess.run(
                [scripts / "check-contracts"],
                text=True,
                capture_output=True,
                cwd=tmp_root,
            )
            return result.returncode, result.stderr

    def test_fails_for_each_model_id_example(self):
        base = ROUTER.read_text()
        for model_id in MODEL_IDS:
            rc, stderr = self._run_in_temp_root(base + f"\n{model_id}\n")
            self.assertEqual(rc, 1, (model_id, stderr))
            self.assertIn("forbidden:", stderr)
            self.assertIn(model_id, stderr)

    def test_fails_for_each_base_url_form(self):
        base = ROUTER.read_text()
        for url in BASE_URLS:
            rc, stderr = self._run_in_temp_root(base + f"\nSee {url}\n")
            self.assertEqual(rc, 1, (url, stderr))
            self.assertIn("forbidden:", stderr)
            self.assertIn(url, stderr)

    def test_fails_for_each_deleted_script_name(self):
        base = ROUTER.read_text()
        for name in DELETED_SCRIPTS:
            rc, stderr = self._run_in_temp_root(base + f"\nscripts/{name}\n")
            self.assertEqual(rc, 1, (name, stderr))
            self.assertIn("forbidden:", stderr)
            self.assertIn(name, stderr)

    def test_fails_for_libexec_name(self):
        base = ROUTER.read_text()
        rc, stderr = self._run_in_temp_root(base + "\nlibexec/foo\n")
        self.assertEqual(rc, 1, stderr)
        self.assertIn("forbidden:", stderr)
        self.assertIn("libexec", stderr)

    def test_fails_at_91_lines_with_and_without_trailing_newline(self):
        base_lines = ROUTER.read_text().splitlines()
        pad_count = 91 - len(base_lines)
        padded_body = "\n".join(base_lines + ["# pad"] * pad_count)
        self.assertEqual(len(padded_body.splitlines()), 91)

        rc, stderr = self._run_in_temp_root(padded_body)
        self.assertEqual(rc, 1, stderr)
        self.assertIn("forbidden:", stderr)
        self.assertIn("91", stderr)

        rc, stderr = self._run_in_temp_root(padded_body + "\n")
        self.assertEqual(rc, 1, stderr)
        self.assertIn("forbidden:", stderr)
        self.assertIn("91", stderr)

    def test_passes_at_90_lines_with_padding(self):
        lines = ROUTER.read_text().splitlines()
        bare_names = "cursor deepseek codex haiku Claude"
        pad_count = 90 - len(lines) - 1
        skill = "\n".join(lines + [bare_names] + ["# pad"] * pad_count) + "\n"
        self.assertEqual(len(skill.splitlines()), 90)
        rc, stderr = self._run_in_temp_root(skill)
        self.assertEqual(rc, 0, stderr)


if __name__ == "__main__":
    unittest.main()
