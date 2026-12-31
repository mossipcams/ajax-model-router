# model-router Agent Notes

- `ajax-model-router` is the canonical source for the guidance skill bundle.
- This repo holds `skills/model-router` (when and how to use `ajax delegate`)
  and `skills/root-cause`. Ajax owns model selection, dispatch, queueing,
  isolation, route health, retries, fallback, and result checks.
- `.codex/skills` and `.claude/skills` are symlink views only — never put real
  files there.
- Do not manually edit copied orchestrator-specific versions.
- Use symlinks where possible.
- If symlinks are not possible, copied installs must have drift detection.
- Do not add MCP, wrappers, generated subagents, or routing enforcement unless
  explicitly requested.
- Do not rename the skill to `ajax-model-router`.
- Do not put model IDs or URLs in `skills/model-router/SKILL.md`.
- No routing or dispatch logic belongs in this repo.
- You are not going to need it: do not add features, abstractions, configuration,
  or dependencies for hypothetical future needs. Implement only what the current
  task requires.
- Prefer reusing existing code over writing a new equivalent. Search before you
  write.
