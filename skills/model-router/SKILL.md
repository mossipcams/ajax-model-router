---
name: model-router
description: Thin control plane — pick executor, model, risk, scope, verification, and fallback for one bounded coding task.
---

# Model Router

Thin control plane for one bounded coding task. Decide who runs, which model,
risk, scope, verification expectation, and fallback — then execute and verify.
Do not prescribe the delegate’s implementation procedure.

This skill owns shared routing and acceptance rules. Delegate skills
(`cursor-delegate`, `pi-delegate`, `codex-delegate`) are thin tool adapters.
If a delegate skill conflicts with this file, this file wins.

## Pipeline

```text
route → execute → verify
```

Semantic analysis (optional, enabled by default) informs routing but never
chooses the final model:

```text
facts → eligible routes → optional sensor decision → deterministic policy → delegate
```

1. **Route** — collect deterministic facts; apply hard constraints to compute
   eligible routes; optionally let the routing sensor (local GLiNER by default,
   `scripts/analyze-task`) evaluate the eligible routes; validate its decision;
   apply deterministic policy and registry keys; emit one `EXECUTION` decision.
   Sensor failure never blocks routing.
2. **Execute** — run under the selected delegate, model, and scope. `R-PARENT` is
   Q&A and planning only — never parent-local implementation writes.
3. **Verify** — accept, revise, discard, or escalate using risk-proportional review.

Do not reroute between artificial lifecycle stages. Reroute only when:

- the selected executor fails,
- required scope materially changes,
- new information changes the risk level, or
- the task cannot be completed by the selected model.

## Roles

| Role | Owns |
|---|---|
| **Router** | Classification; executor and model; risk; scope; verification expectation; fallback |
| **Delegate** | Investigation inside scope; implementation; test selection; verification; user-requested commits, pushes, and PR creation |
| **Parent** | Planning; routing; acceptance; proportional review; retry, rejection, or escalation |

The parent writes the plan when required. The parent (orchestrator) never
performs implementation: no product or docs writes, no commits, pushes, merges,
rebases, branch creation, branch switches, or PR creation. Route
(`EXECUTION`), review the delta, and accept.

Before dispatch, the parent must not Grep, Read, or search the repository to
gather context or reconstruct the implementation. Name outcome, acceptance,
bounded `SCOPE`, and `VERIFY` on `EXECUTION` and dispatch. If `SCOPE` is wrong,
the delegate stops and the parent emits a new `EXECUTION` — do not explore to perfect scope first. The delegate investigates inside `SCOPE`. After execute,
risk-based review of the delegate report and actual delta is allowed; do not
read the whole subsystem for that review unless risk requires it.

## Model Registry

Only this table owns provider model IDs. Route rules refer to registry keys;
the decision copies the corresponding exact ID into `MODEL`.

| Key | Model ID | Agent | Provider | Base URL | Context | Max output |
|---|---|---|---|---|---:|---:|
| `CODEX` | `gpt-6-astra` | `codex` | — | — | — | — |  ← explicit user ask only; never fallback or retry
| `CURSOR` | `composer-2.5` | `cursor` | — | — | — | — |
| `DEEPSEEK` | `opencode-go/deepseek-v4.1-flash` | `pi` | — | — | — | — |
| `QWEN` | `local/current` | `pi` | `local` | `http://127.0.0.1:18000/v1` | server | server |  ← alias; whatever llama-server has loaded
| `HAIKU` | `claude-haiku-5-5` | `claude` | — | — | — | — |  ← via Claude Code, never Cursor

Cheap-only policy: Cursor runs only the `CURSOR` registry model (Composer 2.5 standard, never Fast), which
draws from Cursor's included weekly pool (AA Coding Agent Index Nov 2026: 38 at
~$0.09/task; cheapest Cursor option, not the strongest). No route, fallback, or retry ever
selects Claude Opus or GPT Astra; `CODEX` exists only for an explicit user
ask. Adding a Cursor model requires it to be cheap on price/performance.

## Execution Decision

Emit exactly one decision per task before execution. Omit inapplicable optional
fields rather than inventing placeholders.

```yaml
EXECUTION:
  AGENT: parent | cursor | codex | pi | claude
  MODEL: <exact ID from Model Registry or NONE>
  RISK: low | medium | high
  SCOPE:
    - <allowed paths or subsystem>
  VERIFY:
    - <commands or acceptance checks>
  FALLBACK: <agent/model or STOP>
  REASON: <one sentence>
```

`AGENT: parent` is for pure Q&A, architecture planning, and parent-owned
acceptance — not for writing the change when a delegate can do it.

## Invariants

- Current directory is already the task worktree.
- All implementation — including user-requested commits and pull requests —
  runs through the selected delegate.
- When the user asks to create a PR, the delegate runs the repository's local
  verification gate, commits if needed, pushes, and opens the PR with the
  repository's documented PR command (for example `scripts/gh-pr-create`); raw
  `gh pr create` only when the repository documents none. The
  parent reports the PR URL after reviewing the delta. Still no merge, rebase,
  force-push, or branch switch unless the user explicitly asked.
- Never create worktrees or new branches without explicit user authority.
- Delegates must not commit, push, merge, rebase, create branches, or switch
  branches unless the user explicitly requested that behavior (a PR request
  implies commit, push, and opening the PR).
- Edit only paths inside `SCOPE`. Expanding scope requires a new `EXECUTION`.
- Empty diff plus a success claim is failure.
- Stop after two failed execute rounds (bounded retry).
- Escalate destructive, security-sensitive, authentication, session, PTY,
  supervisor, and data-loss risks rather than forcing a low-risk path.

## Route

Follow the first matching rule. Copy a selected registry value into `MODEL`.

**Required for bounded implementation routes:** before emitting `EXECUTION`, run
`scripts/analyze-task --execution` with the task payload (stdin JSON or
`--input`); it prints only the execution block. Copy
`AGENT`, `MODEL`, `RISK`, `REASON`, and `FALLBACK` from `output.execution` —
deterministic policy selects the executor and registry model; never copy model
choices from raw sensor fields. When present, also copy `SCOPE` and `VERIFY`
from the same block. Sensor failure still emits `execution` via the existing
fallback;
parents copy that block unchanged. Do **not** call `analyze-task` from
`run-transaction`, `run-delegate`, or execute — routing must finish before
dispatch. Skip `analyze-task` for `R-PARENT` (pure Q&A or architecture
planning with no implementation write).

| Rule | Condition | `AGENT` | Model key | Notes |
|---|---|---|---|---|
| `R-PARENT` | Pure Q&A or architecture planning (no implementation write) | `parent` | none | Local only |
| `R-EXPLICIT-MODEL` | Explicit user/model override | requested | requested | Always wins over the sensor |
| `R-CODEX` | User explicitly asked Codex to implement | `codex` | `CODEX` | Always wins over the sensor |
| `R-DEEPSEEK-SPEC` | Recorded unresolved specification or architecture uncertainty | `pi` | `DEEPSEEK` | Always wins over the sensor |
| `R-RETRY-ESCALATE` | Retry after a failed attempt | `cursor`/`pi` | `CURSOR`/`QWEN` | QWEN, DEEPSEEK or HAIKU → CURSOR; CURSOR → QWEN. Never a premium model |
| `R-QWEN` | No exception matched | `pi` | `QWEN` | Default implementation: always first (local, cheap) |
| `R-DEEPSEEK-FALLBACK` | QWEN unavailable (down, not busy) and not high-risk | `pi` | `DEEPSEEK` | First fallback for local, at any task size |
| `R-HAIKU` | Switched off: `analyze-task` never picks it | `claude` | `HAIKU` | Explicit user ask only; never fallback or retry |
| `R-CURSOR` | QWEN unavailable, and DEEPSEEK unavailable or the task high-risk | `cursor` | `CURSOR` | Last-resort implementation |
| `R-STOP` | Selected tool unavailable and every fallback exhausted; or task exceeds one bounded behavior | — | — | `FALLBACK: STOP` |

Default implementation agent is `pi` / `QWEN`. Its availability fallback is `pi` /
`DEEPSEEK`, then `cursor` / `CURSOR`; high-risk tasks skip `DEEPSEEK`. QWEN goes first for every
implementation task, trivial or not; divert only when an exception row above
it matches. The semantic sensor is disabled and never picks the route.

Under the opencode orchestrator the only route is `R-DEEPSEEK` (`pi` / `DEEPSEEK`):
skip the sensor and every other row, including explicit-model, retry-escalation,
and fallback rows. DEEPSEEK limits still hold: a high-risk task, or one over 2
files / ~60 changed lines, ends in `FALLBACK: STOP` with the reason — never
widen to another model.

`QWEN` size gate: one `QWEN` dispatch has at most 4 files in `SCOPE` and about
80 tool calls of work. Measured on 125 local runs: 1–4 files timed out 10–14% and
finished within ~530s at p90; 5+ files timed out ~30%. Split anything larger into
sequential slices of at most 4 files, each of which builds and verifies on its own,
and dispatch each slice as its own `EXECUTION` with only that slice's context. If it
cannot be sliced (a type change that only compiles across many files), route it to
`CURSOR`; do not send it to `QWEN`.

If the selected tool is unavailable, reroute once via `FALLBACK` to the next
matching agent; never retry the same unavailable tool. `STOP` only when no
agent remains. `FALLBACK` is never the selected route itself: `analyze-task`
emits it plus `FALLBACK_CHAIN` (every other eligible route as `agent/model`,
stronger routes first, except that DeepSeek comes first after QWEN and never
after any other route). Pass the chain
as context `fallback_chain` and `run-transaction` walks it automatically when a
delegate is unavailable (quota, plan, auth, rate limit, missing CLI;
`TOOL_UNAVAILABLE` / `MISSING_TOOL`) and left the tree untouched. Each skipped
attempt is recorded in `artifacts.fallback_attempts`.

Route health: dispatch results land in `~/.ajax-router/route-health.json`
(15-minute TTL). `analyze-task` treats routes that failed recently as
unavailable, so routing skips them; it never probes. Some adapters (pi) swallow
provider errors and just end the turn, so a `FAILED` round that left the tree
untouched is confirmed with a one-line probe of that route before falling back.
`scripts/check-routes` probes every registry route on demand.

### Risk

Assign `RISK` from observable task facts — not from ceremony:

| `RISK` | Typical signals |
|---|---|
| `low` | Localized, well-specified, reversible; docs/boilerplate/exact edits |
| `medium` | Multi-file behavior change inside one subsystem; unclear but bounded |
| `high` | Auth, security, session, PTY, supervisor, destructive ops, data-loss, or architecture-wide impact |

Escalate to `high` (and prefer `FALLBACK` / parent review) for destructive,
security-sensitive, authentication, session, PTY, supervisor, and data-loss
work. Do not apply high-risk ceremony to routine changes.

## Dispatch

Replace detailed implementation packets with this outcome-based prompt. The
parent owns planning and routing only — no pre-dispatch repo exploration. The
delegate owns investigation, edit selection, test selection, and verification.
Empty sections are omitted. Every dispatch is stateless: the parent assembles the full prompt for initial
work and for every revision; delegates run one-shot `acpx exec` with no saved
sessions.

```text
You are already the selected implementation worker. Implement in-process.
Never spawn native Cursor Task, best-of-n, or any other subagent.
Never merge, rebase, force-push, or switch branches. Commit, push, branch, or open a PR only if the user explicitly asked, after the local verification gate. Open the PR with the repository's documented PR command (for example `scripts/gh-pr-create` when its AGENTS.md or docs require it); use raw `gh pr create` only when none is documented.

Implement the requested outcome.

Task:
<user request>

Scope (edit only these):
- <paths or subsystem>

Acceptance:
- <required behavior>

Verify with:
- <VERIFY from EXECUTION>

Investigate the repository as needed.
Choose the implementation approach.
Run appropriate verification.
Stop if completing the task requires expanding beyond the allowed scope.
Report a check as `known_fail` only if it failed for a reason unrelated to your change (it already failed before it, or a tool is missing) or was meant to fail (a regression test run before the fix), and give that reason in its DETAILS. COMPLETE then also needs a `pass`; any `fail` makes COMPLETE invalid.

End with only this report:
ROUTER_REPORT_BEGIN
DELEGATE_REPORT:
  STATUS: COMPLETE | BLOCKED | FAILED
  CHANGED_FILES: [<paths>]
  VERIFICATION:
    - TYPE: test | build | lint | typecheck | integration | manual | other
      COMMAND: <command or NONE>
      RESULT: pass | fail | known_fail | skipped | blocked
      DETAILS: <short>
  CONCERNS: []
ROUTER_REPORT_END
```

A success claim without verification entries is failure. `fail` items make
`COMPLETE` invalid. `known_fail` items do not, but each needs a reason in
`DETAILS`, and the report then needs a `pass` item too.

## Execute controls

Write-mode work uses `scripts/run-transaction` for deterministic safety only:

```text
before_execute → snapshot → execute → after_execute → log_outcome
```

During `execute`, `scripts/run-delegate` streams `subagent_status` NDJSON on
stdout for Ajax Chat while preserving the normal delegate report stream. Raw
child ACP remains in `run/raw.log`. Nested agents created inside Cursor/Codex/Pi
are visible only when that harness emits them through ACP; every router-launched
child gets live status from its acpx JSON stream (not from polling
`acpx status`). Cursor delegates also wrap `cursor-agent` with
`libexec/cursor_acp_filter.py` so unsupported `cursor/*` extension RPCs are
answered locally instead of killing the acpx turn.

Inside an Ajax task (`AJAX_DELEGATE_TOKEN` set and `ajax` on PATH), execute
(`scripts/run-delegate`, whether called by `run-transaction` or directly) runs
the delegate through `ajax delegate spawn --wait` as an Ajax child run (its own
chat, transcript, approvals and sandbox) instead of starting acpx. Ajax shows
the child run itself, so no `subagent_status` NDJSON is emitted;
`run/ajax_run.json` (and `artifacts.ajax_run` under `run-transaction`) holds its
`run_id` and `session_handle`. The timeout becomes the child's Ajax `--budget`
(counted from when it starts running; the client wait is 4x that to cover
queue time), and `--sandbox read-only` becomes `--access read-only`. The git guard, report parsing and fallback chain
work as before. If Ajax is unreachable before a run exists (exit 3), execute
uses acpx.

Run every dispatch as a background command: start `scripts/run-transaction` (or
`scripts/run-delegate`) with the harness's background option (Claude Code: Bash
`run_in_background: true`). Then arm a live status watch on that background
task's output file (Claude Code / Claude Agent SDK: the `Monitor` tool, timeout
at its maximum, re-armed on expiry while the dispatch is still running):

```bash
last=0; tail -n +1 -f "<task output file>" | grep --line-buffered '"type":"subagent_status"' | while IFS= read -r l; do case "$l" in *'"state":"waiting_for_permission"'*|*'"state":"stalled"'*|*'"state":"failed"'*|*'"state":"cancelled"'*) echo "$l";; *'"state":"tool_call"'*) now=$(date +%s); if [ $((now-last)) -ge 180 ]; then echo "$l"; last=$now; fi;; esac; done
```

The filter drops `running` events ("Generating response", "Tool finished",
"Planning"), passes at most one `tool_call` event per three minutes, and always
passes permission waits, stalls, failures, and cancellations. Completion arrives
as the background task's own notification, so the filter skips `completed`.

End the turn with one line naming what is in flight. On a Monitor event post one
short progress line only when it reports something not yet said (a new file or
step, or an attention state); otherwise end the turn without text. When the completion
notification arrives, stop the monitor (`TaskStop`) and post a short progress
update (result checked, what runs next) before the next dispatch. A foreground
dispatch blocks the turn and leaves Ajax Chat on one silent command row until
it ends. Do not poll the output on a timer or sleep loop; the Monitor events and
the completion notification re-invoke you. Do not add `&`, `nohup`, or `disown`
inside the command — the background option already detaches it, and a
shell-backgrounded dispatch fires the completion notification immediately.
Harnesses without `Monitor` fall back to completion-only updates; harnesses
without background commands run it in the foreground.

Kept because removing them causes concrete failures:

| Control | Failure prevented |
|---|---|
| Worktree / branch safety | Accidental commits, branch switches, new worktrees |
| Bounded write scope | Edits outside `SCOPE` |
| Pre/post snapshot + delta | Invisible or unreviewable changes |
| Restore on reject | Leaving rejected edits in the tree |
| Bounded retries | Infinite revise loops |
| Risk escalation | Low-ceremony path for destructive/security work |

```bash
SNAP="$(mktemp -d)"
# context.json: task_id, agent, model, risk, allowed_files, acceptance,
# verify, fallback, fallback_chain, working_directory, snapshot_directory,
# user_request, instructions, revision_findings, allowed_branch (optional)
scripts/run-transaction --context context.json --until-stage after_execute
# parent review (risk-proportional) over delta.json / delta.patch
# on DISCARD:
scripts/delegate-delta restore "$SNAP"
# optional re-run for outcome log:
scripts/run-transaction --context context.json \
  --from-stage log_outcome --until-stage log_outcome \
  --gate-result ACCEPT
```

`before_execute` builds `run/prompt.txt` from the Dispatch wrapper plus
`allowed_files`, `acceptance`, `user_request`, `instructions` (verbatim, under
"Additional instructions"), `revision_findings` (labelled revision findings,
for `REVISE` rounds), and `verify`. Nothing else reaches the delegate; a
top-level `prompt`, `prompt_path`, or `prompt_file` is rejected. Check
`run/prompt.txt` before `execute` when constraints matter.

`allowed_branch` names the one branch the delegate may switch to, for repositories
whose PR command requires its own branch name. Set it only when the user asked for
that PR, and tell the delegate to use that branch in `instructions`. It may not be
empty, `main`, `master`, or `ajax/*`. Any other switch, rewritten history, merge
commit, force-push, or shared-stash change still fails as `GIT_GUARD`; without the
field, every switch does.

Manual snapshot equivalents remain valid for recovery:

```bash
scripts/delegate-snapshot "$SNAP" pre
# ... delegate ...
scripts/delegate-snapshot "$SNAP" post
scripts/delegate-delta inspect "$SNAP" --allowed <path> [--allowed <path>...]
```

`delta.json` records delegate-created/modified/deleted paths and scope
violations. Keep `$SNAP` until acceptance finishes. Snapshot failure → `STOP`
before execute.

## Risk-based review

Parent-local. No delegate review lane.

**Low risk**

- Delegate verification is sufficient by default.
- Parent reviews the summary, diff statistics, and failures.
- Inspect changed hunks only when something looks wrong.

**Medium risk**

- Parent reads all changed hunks.
- Parent checks acceptance criteria against the implementation.
- Rerun important verification when useful.

**High risk**

- Parent independently reviews affected behavior.
- Rerun critical verification.
- Reject unresolved ambiguity or unsafe behavior.

Accept when scope held, acceptance is demonstrated, and verification is
meaningful. A `known_fail` item is a claim, not proof: before accepting, check each
one yourself (it also fails without the change, the tool really is missing, or the
test was meant to fail and passes now). Use `REVISE` once for incomplete work inside scope. A failed
`DEEPSEEK` round revises on `CURSOR` with findings; never pay for a second
`DEEPSEEK` attempt. Every revision — same tool or cross-tool — sends a full
Dispatch prompt assembled by the parent (outcome, scope, acceptance,
findings, and constraints). Use `DISCARD` for a rejected delta. After two failed
rounds, `STOP`.

Read the runner's failure `TYPE` before choosing the next step:

| `TYPE` | Meaning | Action |
|---|---|---|
| `PROVIDER_ERROR` | Model server failed after the harness's own retries | Runner already retried once; if it persists the route is marked down |
| `TIMEOUT` | Delegate was working but the task was too big (`tool_calls`, `idle` in detail) | Never re-run on the same route or raise the timeout; escalate or split. Pass partial edits as revision findings |
| `BLOCKED` (call budget) | Local model hit its tool-call budget | Same as `TIMEOUT`, but the report says what remains |
| `MISSING_STRUCTURED_REPORT`, `STATUS: NEEDS_REVIEW` | Model ended normally without a report, but changed files or ran read-only | Not a failure: no retry, fallback, or route-health mark. Read its final text (`run/raw.log.message`), review the delta, and run `VERIFY` yourself, then accept, `REVISE`, or `DISCARD` |
| `MISSING_STRUCTURED_REPORT`, `STATUS: FAILED` | No final text, or a write run that left the tree untouched | One `REVISE` at most |
| `SERVER_DOWN` | Local model server died mid-run (GPU taken for training) | Runner already resumed the partial edits on the next fallback route; review that route's delta as usual |

DISCARD is a verdict, not permission to reset the worktree. Run
`scripts/delegate-delta restore "$SNAP"`; it verifies current non-ignored
state still equals the post snapshot, then restores only delegate paths to
pre-execute content. Concurrent change → `STOP` before restore.
Never use `git reset`, `git checkout`, `git clean`, or a blanket restore.

## Outcome logging

Lightweight and non-blocking. Prefer omitting unknown fields over inventing
precision.

```text
requested_agent:
actual_agent:
success:
revision_needed:
escaped_defect:
cost:
duration:
```

Use `scripts/router-log`. Logging must not block execution; a log write
failure is a warning, not a hard stop.

Optional semantic routing metadata may be recorded via
`--routing-event` (JSON) into a `routing-events.jsonl` sidecar beside the TSV.
The sensor has no final routing authority; its route probabilities stay
separate from raw evidence. Do not persist chain-of-thought or raw task
contents.

## Semantic analysis (optional)

The routing sensor evaluates the eligible execution routes directly — it does
not generate task features. Ajax deterministic policy retains final authority.

- **Engine** — a local GLiNER2.5 classifier (`fastino/GLiNER2.5-Decide`) in
  the router venv, run via `libexec/semantic/gliner_bridge.py` (the only place
  `gliner2` is imported; set up with `scripts/setup-gliner`).
- **Configuration** — `config/semantic_analysis.toml` (`enabled = true` by
  default; degrades when the sensor is unavailable).

- **Facts first** — explicit model override, changed files, diff size, retry
  state, and other objective inputs are collected before any sensor call. Hard
  constraints remove ineligible routes (availability, high-risk lanes) before
  inference; the sensor sees only compact decision-relevant task information,
  never source files or large repository context.
- **Validated decision** — the sensor returns a registry route key
  (`DEEPSEEK`/`QWEN`/`HAIKU`/`CURSOR`/`CODEX`), route probabilities, and complexity and
  ambiguity scores (1–5). `RouteDecision` and `ContextRequirements` use typed
  validation; invalid sensor output is rejected.
- **Deterministic policy** — registry keys select the executor; hard rules
  (explicit override, auth/security/session/PTY/data-loss risk, model/harness
  availability, retry escalation, SKILL route-table
  exceptions) cannot be overridden by sensor output. The sensor's route is used
  only when it names an eligible route at or above the confidence threshold;
  otherwise the existing deterministic default applies.
- **Graceful degradation** — disabled, missing venv/model, timeout, invalid
  JSON, low confidence, or unreachable engine → continue with deterministic
  default routing.
- **Explanation** — `scripts/analyze-task` emits structured fields (facts,
  eligible routes, selected route, route probabilities/confidence, complexity,
  ambiguity, fallback usage, matched rule, context strategy); no
  chain-of-thought.
