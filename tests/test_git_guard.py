import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from libexec.run_delegate import git_state, git_violations


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=check,
    )


def init_repo(path):
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test User")
    git(path, "config", "user.email", "test@example.com")
    (path / "f").write_text("a\n")
    git(path, "add", "f")
    git(path, "commit", "-m", "init")


class GitGuardTests(unittest.TestCase):
    def test_non_git_dir_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            self.assertIsNone(git_state(path))
            self.assertEqual(git_violations(path, None, None), [])

    def test_no_change_no_violations(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            init_repo(repo)
            state = git_state(repo)
            self.assertEqual(git_violations(repo, state, state), [])

    def test_normal_commit_no_violations(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            init_repo(repo)
            before = git_state(repo)
            (repo / "f").write_text("b\n")
            git(repo, "add", "f")
            git(repo, "commit", "-m", "second")
            after = git_state(repo)
            self.assertEqual(git_violations(repo, before, after), [])

    def test_branch_switch_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            init_repo(repo)
            git(repo, "branch", "other")
            before = git_state(repo)
            git(repo, "checkout", "other")
            after = git_state(repo)
            self.assertIn("branch changed", git_violations(repo, before, after))

    def test_reset_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            init_repo(repo)
            (repo / "f").write_text("b\n")
            git(repo, "add", "f")
            git(repo, "commit", "-m", "second")
            before = git_state(repo)
            git(repo, "reset", "--hard", "HEAD~1")
            after = git_state(repo)
            self.assertIn("history rewritten", git_violations(repo, before, after))

    def test_merge_commit_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            init_repo(repo)
            git(repo, "checkout", "-b", "feature")
            (repo / "f").write_text("feature\n")
            git(repo, "add", "f")
            git(repo, "commit", "-m", "feature")
            git(repo, "checkout", "main")
            (repo / "g").write_text("main\n")
            git(repo, "add", "g")
            git(repo, "commit", "-m", "main work")
            before = git_state(repo)
            git(repo, "merge", "feature")
            after = git_state(repo)
            self.assertIn("merge commit created", git_violations(repo, before, after))

    def test_force_push_upstream_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bare = root / "origin.git"
            repo = root / "repo"
            bare.mkdir()
            repo.mkdir()
            git(root, "init", "--bare", str(bare.name))
            init_repo(repo)
            git(repo, "remote", "add", "origin", str(bare))
            git(repo, "push", "-u", "origin", "main")
            before = git_state(repo)
            (repo / "f").write_text("amended\n")
            git(repo, "commit", "--amend", "-m", "init amended")
            git(repo, "push", "--force", "origin", "main")
            after = git_state(repo)
            self.assertIn("force-push", git_violations(repo, before, after))

    def test_stash_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            init_repo(repo)
            before = git_state(repo)
            (repo / "f").write_text("dirty\n")
            git(repo, "stash", "push", "-m", "wip")
            after = git_state(repo)
            self.assertIn("shared stash touched", git_violations(repo, before, after))

    def test_none_before_or_after_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            init_repo(repo)
            state = git_state(repo)
            self.assertEqual(git_violations(repo, None, state), [])
            self.assertEqual(git_violations(repo, state, None), [])


if __name__ == "__main__":
    unittest.main()
