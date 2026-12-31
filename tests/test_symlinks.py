import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / "skills" / "model-router"
SKILLS = ("model-router", "root-cause")
BASES = (".agents", ".cursor", ".codex", ".claude")


class SymlinkTests(unittest.TestCase):
    def test_router_is_canonical_under_skills(self):
        self.assertTrue((CANONICAL / "SKILL.md").is_file())
        self.assertTrue((CANONICAL / "agents" / "openai.yaml").is_file())
        self.assertFalse((ROOT / "SKILL.md").exists())

        for base in (".codex", ".claude"):
            link = ROOT / base / "skills" / "model-router"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), CANONICAL.resolve())
            self.assertNotEqual(
                os.path.commonpath((link, link.resolve())), str(link.resolve())
            )

    def _install(self, target: Path, force: bool = False) -> subprocess.CompletedProcess:
        cmd = [ROOT / "scripts" / "install-symlinks", "--target", target]
        if force:
            cmd.append("--force")
        return subprocess.run(cmd, text=True, capture_output=True)

    def _assert_eight_skill_links(self, target: Path, *, scripts_bare: bool = False):
        for base in BASES:
            for skill in SKILLS:
                link = target / base / "skills" / skill
                self.assertTrue(link.is_symlink(), str(link))
                self.assertEqual(
                    link.resolve(),
                    (ROOT / "skills" / skill).resolve(),
                    str(link),
                )
        if not scripts_bare:
            return
        scripts_dir = target / "scripts"
        if scripts_dir.is_dir():
            self.assertEqual(list(scripts_dir.iterdir()), [])
        else:
            self.assertFalse(scripts_dir.exists())

    def test_install_creates_eight_links_and_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.mkdir()
            first = self._install(target)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            self._assert_eight_skill_links(target, scripts_bare=True)

            check = subprocess.run(
                [ROOT / "scripts" / "check-symlinks", "--target", target],
                text=True,
                capture_output=True,
            )
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

            second = self._install(target)
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
            self._assert_eight_skill_links(target, scripts_bare=True)

    def _seed_prune_fixture(self, target: Path):
        target.mkdir(parents=True)
        scripts = target / "scripts"
        scripts.mkdir()
        for base in BASES:
            (target / base / "skills").mkdir(parents=True)

        root = ROOT.resolve()
        repo_alias = target / "repo-alias"
        repo_alias.symlink_to(root, target_is_directory=True)

        self._own_dead_links = [
            scripts / "run-delegate",
            scripts / "rel-into-root",
            scripts / "dead link",
            target / ".agents" / "skills" / "pi-delegate",
            target / ".cursor" / "skills" / "pi-delegate",
            target / ".codex" / "skills" / "model-router.backup.20261231T033805Z",
            target / ".claude" / "skills" / "codex-delegate",
            scripts / "through-parent",
        ]

        (scripts / "run-delegate").symlink_to(root / "scripts" / "run-delegate")
        rel_target = root / "skills" / "pi-delegate"
        (scripts / "rel-into-root").symlink_to(
            os.path.relpath(rel_target, start=scripts.resolve())
        )
        (scripts / "dead link").symlink_to(root / "skills" / "pi-delegate")
        (target / ".agents" / "skills" / "pi-delegate").symlink_to(
            root / "skills" / "pi-delegate"
        )
        (target / ".cursor" / "skills" / "pi-delegate").symlink_to(
            root / "skills" / "pi-delegate"
        )
        (
            target
            / ".codex"
            / "skills"
            / "model-router.backup.20261231T033805Z"
        ).symlink_to(root / "skills" / "pi-delegate")
        (target / ".claude" / "skills" / "codex-delegate").symlink_to(
            root / "skills" / "pi-delegate"
        )
        (scripts / "through-parent").symlink_to(
            str(repo_alias / "scripts" / "run-delegate")
        )

        (scripts / "real-file.txt").write_text("keep")
        real_skill = target / ".claude" / "skills" / "real-skill"
        real_skill.mkdir()
        (real_skill / "SKILL.md").write_text("x")

        foreign_file = target / "foreign-target.txt"
        foreign_file.write_text("external")
        foreign_live = scripts / "foreign-live"
        foreign_live.symlink_to(foreign_file)
        foreign_dead = scripts / "foreign-dead"
        foreign_dead.symlink_to("/nonexistent-foreign-path-ajax-router")
        sibling_dead = scripts / "sibling-dead"
        sibling_dead.symlink_to(Path(str(root) + "__other") / "gone")
        chain_outer = target / ".agents" / "skills" / "chain"
        chain_inner = target / ".agents" / "skills" / ".inner"
        chain_inner.symlink_to(root / "skills" / "pi-delegate")
        chain_outer.symlink_to(chain_inner)

        self._unchanged_readlinks = {
            str(foreign_dead): os.readlink(foreign_dead),
            str(sibling_dead): os.readlink(sibling_dead),
            str(chain_outer): os.readlink(chain_outer),
        }

    def _assert_own_dead_links_removed(self, _target: Path):
        for path in self._own_dead_links:
            self.assertFalse(os.path.lexists(path), str(path))

    def _assert_prune_kept(self, target: Path):
        scripts = target / "scripts"
        foreign_file = target / "foreign-target.txt"
        self.assertTrue((scripts / "real-file.txt").is_file())
        self.assertTrue(
            (target / ".claude" / "skills" / "real-skill" / "SKILL.md").is_file()
        )
        self.assertTrue((scripts / "foreign-live").is_symlink())
        self.assertEqual(
            (scripts / "foreign-live").resolve(), foreign_file.resolve()
        )
        foreign_dead = scripts / "foreign-dead"
        sibling_dead = scripts / "sibling-dead"
        chain_outer = target / ".agents" / "skills" / "chain"
        self.assertTrue(foreign_dead.is_symlink())
        self.assertFalse(foreign_dead.exists())
        self.assertEqual(
            os.readlink(foreign_dead),
            self._unchanged_readlinks[str(foreign_dead)],
        )
        self.assertTrue(sibling_dead.is_symlink())
        self.assertFalse(sibling_dead.exists())
        self.assertEqual(
            os.readlink(sibling_dead),
            self._unchanged_readlinks[str(sibling_dead)],
        )
        self.assertTrue(chain_outer.is_symlink())
        self.assertEqual(
            os.readlink(chain_outer),
            self._unchanged_readlinks[str(chain_outer)],
        )

    def test_prune_dead_canonical_links_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            self._seed_prune_fixture(target)
            out = self._install(target)
            self.assertEqual(out.returncode, 0, out.stderr + out.stdout)
            self._assert_own_dead_links_removed(target)
            self._assert_prune_kept(target)
            self._assert_eight_skill_links(target)

    def test_prune_dead_canonical_links_with_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            self._seed_prune_fixture(target)
            out = self._install(target, force=True)
            self.assertEqual(out.returncode, 0, out.stderr + out.stdout)
            self._assert_own_dead_links_removed(target)
            self._assert_prune_kept(target)
            self._assert_eight_skill_links(target)

    def test_reject_ancestor_pointing_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.mkdir()
            install = self._install(target)
            self.assertEqual(install.returncode, 0, install.stderr)

            installed = target / ".codex" / "skills" / "model-router"
            installed.unlink()
            installed.symlink_to(target, target_is_directory=True)
            check = subprocess.run(
                [ROOT / "scripts" / "check-symlinks", "--target", target],
                text=True,
                capture_output=True,
            )
            self.assertNotEqual(check.returncode, 0)
            self.assertIn("ancestor-pointing", check.stdout + check.stderr)


if __name__ == "__main__":
    unittest.main()
