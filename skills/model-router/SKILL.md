---
name: model-router
description: When and how to delegate work inside an Ajax task with `ajax delegate`. Use before investigating, researching, implementing, testing or reviewing anything substantive.
---

# Delegating with Ajax

Ajax picks the model, queues, isolates, retries and falls back. You decide what
to delegate and whether to accept the result.

If `AJAX_DELEGATE_TOKEN` is not set, you are the worker or outside Ajax: do the
work yourself.

## When

Delegate as soon as a task has a clear outcome. Do not explore first to perfect
the scope; delegate the exploring.

| Kind | Use it for |
|---|---|
| `investigate` | finding a cause, mapping code, checking a claim |
| `research` | documentation, libraries, outside facts |
| `implement` | any change to files |
| `test` | writing tests, reproducing a failure |
| `review` | a second read of a change, by a child that did not write it |

Start independent work at the same time. Review every nontrivial change.

## How

    ajax delegate spawn --kind implement --scope src/auth \
      --prompt "Outcome, acceptance criteria, checks to run" --wait

    ajax delegate spawn --kind investigate --group why-slow --prompt "..."
    ajax delegate spawn --kind research    --group why-slow --prompt "..."

- One child: `--wait`, as a background command if your harness has them.
- Several: the same `--group`, no `--wait`, then end your turn. Ajax messages
  you once when all have finished; read them with `ajax delegate group status G`.
- One outcome per child, at most about four files. `--scope` paths must not
  overlap between children that run together.
- State outcome, acceptance and checks. Ajax adds the working rules and the
  report format, so leave those out.
- Leave out `--model`. Name one (`cursor`, `deepseek`, `codex`, `haiku`) only
  when the user asks, or `deepseek` for a specification question nobody has
  settled. A named model is never swapped for another.
- A queued child is waiting its turn. Do not move it to another model.
- To commit or open a PR: `--kind implement --isolation shared`, and say so in
  the prompt.

## Accepting

1. Read `problems`, then `report`. A report is a claim, not proof.
2. Read the change: `git diff <base_commit> refs/ajax/delegate/<run>`. For
   anything risky (sign-in, security, sessions, data loss), read all of it, rerun
   the important checks and get a `review`: `--kind review --review <run>`.
3. Accept with `ajax delegate apply <run>`. Shared runs are already in place.
4. Not good enough: `ajax delegate retry <run> --prompt "each finding"`. Ajax
   allows one retry. After that, stop and tell the user.
5. Not wanted: `ajax delegate discard <run>`. Never use git reset, checkout or
   clean for this.

A run that ran out of time was too big. Split it instead of repeating it.

`ajax delegate routes` shows which models are available and how busy the local
one is.
