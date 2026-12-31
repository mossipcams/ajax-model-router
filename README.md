# ajax-model-router

Canonical install source for two agent skills:

- **`model-router`** — when and how to delegate inside an Ajax task with
  `ajax delegate`
- **`root-cause`** — investigate before fixing

Ajax picks models, runs the queue, isolates work, checks routes, retries,
falls back, and validates delegate results. This repo is guidance and symlinks
only. Outside an Ajax task there is no `ajax delegate`, and acpx dispatch is
gone.

## Layout

- `skills/model-router/`, `skills/root-cause/` — real skill trees
- `scripts/install-symlinks`, `scripts/check-symlinks`, `scripts/check-contracts`
- `.agents/`, `.cursor/`, `.codex/`, `.claude/skills/` — symlink views after install

## Install and verify

```bash
scripts/install-symlinks --target /path/to/worktree
scripts/install-symlinks --target /path/to/worktree --force   # replace wrong links
scripts/check-symlinks --target /path/to/worktree
scripts/check-contracts
```

`install-symlinks` prunes dead symlinks under the target's `scripts/` and each
`*/skills/` when the link's direct target lies under this canonical repo and
the link no longer resolves. It then installs `model-router` and `root-cause`
into `.agents`, `.cursor`, `.codex`, and `.claude` under `skills/`. No script
symlinks.

Ajax calls `scripts/install-symlinks` with `--target` and optional `--force`; keep
that interface stable.

The canonical checkout should stay on `main` (symlinks point here). After clone,
run once: `git config core.hooksPath .githooks`.

## Tests

```bash
python3 -m unittest discover -s tests
pytest tests/test_post_checkout_guard.py
```
