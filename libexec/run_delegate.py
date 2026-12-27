#!/usr/bin/env python3
"""Run router delegates through acpx (ACP client) for cursor, codex, pi, and claude."""

import argparse
import json
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acpx_events import (
    classify_connection_closed,
    ignorable_cursor_ext_failure,
    is_active_turn_activity,
    is_connection_closed_message,
    normalize_record,
    parse_jsonl_line,
)
import route_health
import router_state
from lifecycle_context import (
    default_timeout_seconds,
    floor_timeout_seconds,
    validate_allowed_branch,
)
from subagent_status import TERMINAL_STATES, SubagentStatusTracker, emit_ndjson


ROOT = Path(__file__).resolve().parents[1]
PROFILE_BY_TOOL = {"cursor": "cursor", "codex": "codex", "pi": "pi", "claude": "claude"}
CURSOR_FILTER = ROOT / "libexec" / "cursor_acp_filter.py"


def debug_log_path(raw_log):
    return raw_log.parent / "debug.log"


def emit_debug(log_path, message):
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"[ajax-router] {timestamp} {message}\n"
    sys.stderr.write(line)
    sys.stderr.flush()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as handle:
        handle.write(line)


def failed_report(report, reason, summary, *, raw_log=None, debug_log=None):
    if debug_log and raw_log:
        action = f"Inspect {debug_log} and {raw_log}"
    elif raw_log:
        action = f"Inspect {raw_log}"
    else:
        action = "Inspect the preserved raw log"
    text = f"""DELEGATE_REPORT:
  STATUS: FAILED
  CHANGED_FILES: []
  VERIFICATION: []
  CONCERNS:
    - TYPE: {reason}
      DETAIL: {summary}
      RECOMMENDED_ACTION: {action}
"""
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    sys.stdout.write(text)


def terminate_group(process, grace):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.terminate()
        except OSError:
            return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            os.killpg(process.pid, 0)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                pass
            return
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.kill()
        except OSError:
            pass


def message_path(raw_log):
    """Where the delegate's final text is kept for the parent."""
    return raw_log.with_suffix(raw_log.suffix + ".message")


def worktree_files(args):
    """Non-ignored file hashes minus the runner's own logs; None if unreadable (no git)."""
    own = {
        path.resolve()
        for path in (
            args.raw_log,
            message_path(args.raw_log),
            debug_log_path(args.raw_log),
            args.raw_log.parent / "ajax_run.json",
            args.report,
        )
    }
    with tempfile.TemporaryDirectory(prefix="ajax-tree-") as tmp:
        try:
            router_state.capture(Path(tmp), "tree", quiet=True)
            tree = router_state.load_manifest(Path(tmp), "tree")
        except (OSError, RuntimeError, subprocess.CalledProcessError):
            return None
    root = Path(tree["root"])
    return {name: entry for name, entry in tree["files"].items() if root / name not in own}


def needs_review(args, text):
    """For a turn that ended normally without a report: is there work for the parent to
    grade? Not when the text is empty or a provider error, nor on an untouched write run."""
    if not text.strip() or provider_retries_exhausted(text) or unavailable_signature(text):
        return False
    if args.sandbox == "read-only":
        return True
    after = worktree_files(args)
    return None not in (args.files_before, after) and args.files_before != after


def extract_report(args, message):
    command = [ROOT / "scripts" / "extract-report", message, args.report]
    extracted = subprocess.run(command, text=True, capture_output=True)
    if (
        extracted.returncode
        and "TYPE: MISSING_STRUCTURED_REPORT" in extracted.stdout
        and needs_review(args, message.read_text())
    ):
        extracted = subprocess.run([*command, "needs-review"], text=True, capture_output=True)
    sys.stdout.write(extracted.stdout)
    sys.stderr.write(extracted.stderr)
    return extracted.returncode


def extract_report_text(args, text):
    begin = "ROUTER_REPORT_BEGIN"
    end = "ROUTER_REPORT_END"
    start = text.find(begin)
    stop = text.find(end)
    if start >= 0 and stop > start:
        inner = text[start + len(begin) : stop].strip("\n")
        text = f"{begin}\n{inner}\n{end}\n"
    message = message_path(args.raw_log)
    message.write_text(text)
    return extract_report(args, message)


def acpx_path():
    return shutil.which("acpx")


def find_real_cursor_agent(env=None):
    env = os.environ if env is None else env
    explicit = (env.get("CURSOR_ACP_FILTER_REAL_AGENT") or "").strip()
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return str(path.resolve())
    path_var = env.get("PATH")
    for name in ("cursor-agent", "agent"):
        found = shutil.which(name, path=path_var)
        if not found:
            continue
        resolved = Path(found).resolve()
        if resolved == CURSOR_FILTER.resolve():
            continue
        if _is_cursor_agent_shim(resolved):
            continue
        return str(resolved)
    return None


def _is_cursor_agent_shim(path):
    try:
        text = path.read_text()
    except OSError:
        return False
    return "cursor_acp_filter.py" in text


def cursor_agent_path_env(base_env):
    """Prepend PATH shims so acpx launches the cursor ACP filter, not raw agent."""
    real_agent = find_real_cursor_agent(base_env)
    if not real_agent or not CURSOR_FILTER.is_file():
        return base_env, None
    shim_dir = Path(tempfile.mkdtemp(prefix="ajax-cursor-shim-"))
    shim_body = (
        "#!/usr/bin/env bash\n"
        f'exec "{sys.executable}" "{CURSOR_FILTER}" "$@"\n'
    )
    for name in ("cursor-agent", "agent"):
        shim = shim_dir / name
        shim.write_text(shim_body)
        shim.chmod(0o755)
    env = base_env.copy()
    env["CURSOR_ACP_FILTER_REAL_AGENT"] = real_agent
    env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
    return env, shim_dir


def build_acpx_base(args, cwd, executable):
    return [
        executable,
        "--approve-all",
        "--non-interactive-permissions",
        "fail",
        "--format",
        "json",
        "--json-strict",
        "--cwd",
        str(cwd),
        "--model",
        args.model,
        "--timeout",
        str(args.timeout_seconds),
    ]


def build_acpx_command(base, tool, prompt_path):
    profile = PROFILE_BY_TOOL[tool]
    return base + [profile, "exec", "--file", str(prompt_path)]


def _stderr_transport_detail(stderr_lines):
    transport = [
        line.strip()
        for line in stderr_lines
        if line.startswith("[stderr] ")
        and (
            "[cursor-acp-filter]" in line
            or line.startswith("[stderr] [acpx]")
            or "connection closed" in line.lower()
        )
    ]
    return transport


def run_acpx_process(command, args, raw, deadline, debug=None):
    events = queue.Queue()
    report_text = ""
    assistant_text = []
    failure = ""
    failure_reason = "ACP_EVENT_FAILED"
    terminal = False
    saw_activity = False
    tool_calls = 0
    last_activity = time.monotonic()
    stderr_lines = []
    acpx_pid = None
    tracker = None
    # Local routes: llama-server dies when the GPU is taken for training. Check it
    # while the delegate is quiet (healthy Qwen goes silent for minutes, so idle
    # time alone proves nothing) and end the run as soon as the server is gone.
    route = f"{args.tool}/{args.model}"
    watch_local = route_health.local_base_url(route) is not None
    last_liveness = time.monotonic()
    liveness_failures = 0
    if args.run_id and args.parent_task_id:
        tracker = SubagentStatusTracker(
            args.run_id,
            args.parent_task_id,
            args.tool,
            args.model,
            args.task or args.tool,
            emit=emit_ndjson,
            stall_seconds=args.stall_seconds,
        )
        tracker.event("queued", "Waiting to start")
        tracker.event("starting", "Launching delegate")
    env = os.environ.copy()
    if args.model.startswith("local/"):
        # context-fold rewrites history and busts llama.cpp's prefix cache (~40-90s re-prefill),
        # so it must fire late: fold-free turns cost ~7s at 20-40K but ~13-20s past 60K, so a
        # single fold at ~72K (0.55 of the 131K window Pi claims) pays back; earlier folds never did.
        # Two triggers (usage >= FOLD_AT*window, usage > budget cap); the cap sits under the
        # llama slot, now 81920.
        env.update(
            CONTEXTFOLD_BUDGET_CAP="76000",
            CONTEXTFOLD_FOLD_AT="0.55",
            CONTEXTFOLD_COLD_FOLD_AT="0.55",
        )
    shim_dir = None
    if args.tool == "cursor":
        env, shim_dir = cursor_agent_path_env(env)
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            text=True,
            bufsize=1,
            env=env,
        )
        acpx_pid = process.pid
        if debug is not None:
            emit_debug(debug, f"acpx pid={acpx_pid}")
    except OSError as error:
        if tracker:
            tracker.terminal("failed", f"Launch failed: {error}")
        return {
            "exit_code": 1,
            "failure_reason": "ACP_EVENT_FAILED",
            "failure": f"failed to launch acpx: {error}",
        }

    def pump(name, stream):
        try:
            for line in stream:
                events.put((name, line))
        finally:
            events.put((name, None))

    threads = [
        threading.Thread(target=pump, args=("stdout", process.stdout), daemon=True),
        threading.Thread(target=pump, args=("stderr", process.stderr), daemon=True),
    ]
    for thread in threads:
        thread.start()

    eof = set()
    if tracker:
        tracker.event("running", "Delegate active")
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                terminate_group(process, args.term_grace_seconds)
                if tracker:
                    tracker.terminal(
                        "failed",
                        f"Timed out after {args.timeout_seconds:g} seconds",
                    )
                idle = time.monotonic() - last_activity
                return {
                    "exit_code": 124,
                    "failure_reason": "TIMEOUT",
                    "failure": (
                        f"{args.tool} delegation timed out after {args.timeout_seconds:g} seconds "
                        f"({_progress(tool_calls, idle)})"
                    ),
                    "tool_calls": tool_calls,
                }
            try:
                stream, line = events.get(timeout=min(0.1, remaining))
            except queue.Empty:
                stream = None
                line = None
                if tracker:
                    tracker.maybe_stalled()
                now = time.monotonic()
                if (
                    watch_local
                    and now - last_activity >= LOCAL_LIVENESS_SECONDS
                    and now - last_liveness >= LOCAL_LIVENESS_SECONDS
                ):
                    last_liveness = now
                    alive, detail = route_health.local_server_alive(route)
                    liveness_failures = 0 if alive else liveness_failures + 1
                    if debug is not None and not alive:
                        emit_debug(debug, f"local server check failed ({liveness_failures}/2): {detail}")
                    if liveness_failures >= 2:
                        terminate_group(process, args.term_grace_seconds)
                        route_health.record(route, False, f"SERVER_DOWN mid-run: {detail}")
                        failure = (
                            f"local model server went down mid-run ({detail}) after "
                            f"{tool_calls} tool calls"
                        )
                        failure_reason = "SERVER_DOWN"
                        terminal = True
                        break
            if stream is not None:
                if line is None:
                    eof.add(stream)
                elif stream == "stderr":
                    stderr_lines.append(line)
                    raw.write("[stderr] " + line)
                    raw.flush()
                    if "[cursor-acp-filter]" in line and any(
                        marker in line
                        for marker in (
                            "write failed",
                            "read failed",
                            "drain timeout",
                            "child exited nonzero",
                            "signal forward failed",
                        )
                    ):
                        failure = line.strip()
                        failure_reason = "FILTER_NONZERO_EXIT"
                        terminal = True
                    elif line.startswith("[acpx] error:"):
                        failure = line.strip()
                        if is_connection_closed_message(line):
                            failure_reason = classify_connection_closed(
                                saw_activity=saw_activity
                            )
                        else:
                            failure_reason = "ACP_EVENT_FAILED"
                        terminal = True
                else:
                    raw.write(line)
                    raw.flush()
                    record = parse_jsonl_line(line)
                    ignorable = (
                        record is not None
                        and args.tool == "cursor"
                        and ignorable_cursor_ext_failure(record)
                    )
                    if tracker and not ignorable:
                        tracker.handle_stdout_line(line)
                    if record is None:
                        continue
                    if is_active_turn_activity(record):
                        saw_activity = True
                        last_activity = time.monotonic()
                        if _is_new_tool_call(record):
                            tool_calls += 1
                    event = normalize_record(record)
                    if event is None:
                        continue
                    if event.text:
                        assistant_text.append(event.text)
                    if event.report_text:
                        report_text = event.report_text
                    if event.kind == "failed":
                        if args.tool == "cursor" and ignorable_cursor_ext_failure(record):
                            continue
                        failure = event.error or "acpx ACP event reported failure"
                        if is_connection_closed_message(failure):
                            failure_reason = classify_connection_closed(
                                saw_activity=saw_activity
                            )
                        else:
                            failure_reason = "ACP_EVENT_FAILED"
                        terminal = True
                    elif event.kind == "completed":
                        terminal = True
            if process.poll() is not None and "stdout" in eof and "stderr" in eof:
                if not terminal and not failure:
                    code = process.returncode if process.returncode is not None else 1
                    if code not in (0,):
                        failure = f"acpx exited with status {code}"
                        failure_reason = "AGENT_NONZERO_EXIT"
                    else:
                        failure = "delegate exited without a terminal ACP event"
                        failure_reason = "MISSING_TERMINAL_EVENT"
                break
            if (terminal or failure) and "stdout" in eof and "stderr" in eof:
                break
    except KeyboardInterrupt:
        terminate_group(process, args.term_grace_seconds)
        if tracker:
            tracker.terminal("cancelled", "Delegation cancelled")
        return {
            "exit_code": 130,
            "failure_reason": "CANCELLED",
            "failure": f"{args.tool} delegation cancelled",
        }
    finally:
        if process.poll() is None:
            try:
                process.wait(timeout=max(1.0, args.term_grace_seconds))
            except subprocess.TimeoutExpired:
                terminate_group(process, args.term_grace_seconds)
        for thread in threads:
            thread.join(timeout=1)
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                if stream:
                    stream.close()
            except (AttributeError, OSError):
                pass
        if shim_dir is not None:
            shutil.rmtree(shim_dir, ignore_errors=True)

    exit_code = process.returncode if process.returncode is not None else 1
    transport_detail = _stderr_transport_detail(stderr_lines)

    def finish(outcome):
        outcome.setdefault("tool_calls", tool_calls)
        if acpx_pid is not None:
            outcome["acpx_pid"] = acpx_pid
        if transport_detail:
            outcome["transport_detail"] = transport_detail
        if tracker:
            reason = outcome.get("failure_reason", "")
            if reason == "CANCELLED":
                tracker.terminal("cancelled", outcome.get("failure", "Cancelled"))
            elif reason == "TIMEOUT":
                tracker.terminal("failed", outcome.get("failure", "Timed out"))
            elif reason in {
                "ACP_EVENT_FAILED",
                "ACP_CONNECTION_CLOSED_INIT",
                "ACP_CONNECTION_CLOSED_ACTIVE",
                "FILTER_NONZERO_EXIT",
                "AGENT_NONZERO_EXIT",
                "MISSING_TERMINAL_EVENT",
                "MISSING_STRUCTURED_REPORT",
            }:
                tracker.terminal("failed", outcome.get("failure", reason))
            elif outcome.get("report_text"):
                if tracker.state != "completed":
                    tracker.terminal("completed", "Delegate finished")
            else:
                tracker.terminal("failed", outcome.get("failure", "Delegate failed"))
        return outcome

    if exit_code == 3:
        return finish({
            "exit_code": 124,
            "failure_reason": "TIMEOUT",
            "failure": (
                f"{args.tool} delegation timed out after {args.timeout_seconds:g} seconds "
                f"({_progress(tool_calls, time.monotonic() - last_activity)})"
            ),
        })
    if exit_code == 130:
        return finish({
            "exit_code": 130,
            "failure_reason": "CANCELLED",
            "failure": f"{args.tool} delegation cancelled",
        })
    if failure:
        detail = failure
        if transport_detail:
            detail = f"{failure}; transport={' | '.join(transport_detail)}"
        return finish({
            "exit_code": 1,
            "failure_reason": failure_reason,
            "failure": detail,
        })
    if exit_code not in (0,) and not terminal:
        detail = f"acpx exited with status {exit_code}"
        if acpx_pid is not None:
            detail = f"{detail} (acpx pid={acpx_pid})"
        if transport_detail:
            detail = f"{detail}; transport={' | '.join(transport_detail)}"
        return finish({
            "exit_code": exit_code or 1,
            "failure_reason": "AGENT_NONZERO_EXIT",
            "failure": detail,
        })
    if not terminal:
        return finish({
            "exit_code": 1,
            "failure_reason": "MISSING_TERMINAL_EVENT",
            "failure": "delegate produced no terminal ACP event",
        })
    combined = "".join(assistant_text)
    crash = _cursor_step_crash(combined)
    if crash:
        return finish({
            "exit_code": 1,
            "failure_reason": "ACP_EVENT_FAILED",
            "failure": crash,
        })
    if not report_text:
        report_text = combined if _report_text(combined) else ""
    if not report_text:
        if provider_retries_exhausted(combined):
            return finish({
                "exit_code": 1,
                "failure_reason": "PROVIDER_ERROR",
                "failure": "delegate's model provider failed after the harness exhausted its retries",
            })
        if needs_review(args, combined):
            return finish({"exit_code": exit_code, "report_text": combined})
        return finish({
            "exit_code": 1,
            "failure_reason": "MISSING_STRUCTURED_REPORT",
            "failure": "delegate produced no structured report text",
        })
    return finish({"exit_code": exit_code, "report_text": report_text})


def _is_new_tool_call(record):
    params = record.get("params") or {}
    return (params.get("update") or params).get("sessionUpdate") == "tool_call"


def _progress(tool_calls, idle):
    """Working-but-too-big (escalate or split) vs stalled (provider/transport)."""
    return f"tool_calls={tool_calls}, idle {idle:.0f}s"


# Pi narrates its own provider retries into the message stream, then ends the turn
# without a report when the last attempt fails: "Retrying (attempt 3/3, waiting 8s)...".
_PI_RETRY = re.compile(r"Retrying \(attempt (\d+)/(\d+)")


def provider_retries_exhausted(text):
    attempts = _PI_RETRY.findall(text)
    return bool(attempts) and attempts[-1][0] == attempts[-1][1]


def _cursor_step_crash(text):
    if "RetriableError" in text or "Failed to run step, exceeded max retries" in text:
        return text.strip() or "Cursor ACP failed to run step"
    return ""


def _report_text(text):
    if "ROUTER_REPORT_BEGIN" in text and "ROUTER_REPORT_END" in text:
        return text
    return ""


def _log_failure(debug, args, outcome):
    parts = [
        "failure",
        f"reason={outcome['failure_reason']}",
        f"message={outcome['failure']}",
        f"exit={outcome.get('exit_code', 1)}",
        f"raw_log={args.raw_log}",
    ]
    if outcome.get("acpx_pid") is not None:
        parts.append(f"acpx_pid={outcome['acpx_pid']}")
    transport = outcome.get("transport_detail") or []
    if transport:
        parts.append(f"transport={' | '.join(transport)}")
    emit_debug(debug, " ".join(parts))
    failed_report(
        args.report,
        outcome["failure_reason"],
        outcome["failure"],
        raw_log=args.raw_log,
        debug_log=debug,
    )


# Provider replies meaning the tool cannot work right now (quota, plan, auth, rate
# limit). Only consulted after a failed run, so the parent can fall back.
# ponytail: substring scan of the whole raw log, which also echoes the prompt; a
# task text quoting these phrases can misclassify a real failure. The cost is only
# an extra fallback attempt on an untouched tree; parse ACP error events if it bites.
UNAVAILABLE_PATTERNS = (
    ("quota", re.compile(r"upgrade your plan|insufficient_quota|exceeded your current quota|usage limit", re.I)),
    ("auth", re.compile(r"401 unauthorized|incorrect api key|invalid api key|not logged in|authentication required|please (log|sign) in", re.I)),
    ("rate limit", re.compile(r"429 too many requests|rate limit(ed)? exceeded", re.I)),
)


def unavailable_signature(text):
    for label, pattern in UNAVAILABLE_PATTERNS:
        match = pattern.search(text)
        if match:
            return f"{label} ({match.group(0)})"
    return ""


def _git_run(args, cwd):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _remote_refs(cwd, allowed_branch):
    """Sha of the current upstream, and of the allowed branch on any remote, by ref name."""
    upstream = _git_run(["rev-parse", "-q", "--symbolic-full-name", "@{u}"], cwd).stdout.strip()
    patterns = [upstream] if upstream else []
    if allowed_branch:
        patterns.append(f"refs/remotes/*/{allowed_branch}")
    if not patterns:
        return {}
    listed = _git_run(["for-each-ref", "--format=%(refname) %(objectname)", *patterns], cwd)
    return dict(line.split(" ", 1) for line in listed.stdout.splitlines())


def git_state(cwd, allowed_branch=None):
    cwd = Path(cwd)
    inside = _git_run(["rev-parse", "--is-inside-work-tree"], cwd)
    if inside.stdout.strip() != "true":
        return None
    branch_result = _git_run(["symbolic-ref", "-q", "--short", "HEAD"], cwd)
    branch = branch_result.stdout.strip() if branch_result.returncode == 0 else None
    head_result = _git_run(["rev-parse", "-q", "--verify", "HEAD"], cwd)
    head = head_result.stdout.strip() if head_result.returncode == 0 else None
    upstream_result = _git_run(["rev-parse", "-q", "--verify", "@{u}"], cwd)
    upstream = upstream_result.stdout.strip() if upstream_result.returncode == 0 else None
    stash_result = _git_run(["stash", "list", "--format=%H"], cwd)
    return {
        "branch": branch,
        "head": head,
        "upstream": upstream,
        "remote_refs": _remote_refs(cwd, allowed_branch),
        "stash": stash_result.stdout,
    }


def git_violations(cwd, before, after, allowed_branch=None):
    if before is None or after is None:
        return []
    cwd = Path(cwd)
    violations = []
    switched = before["branch"] != after["branch"]
    named = switched and bool(allowed_branch) and after["branch"] == allowed_branch
    if switched and not named:
        violations.append("branch changed")
    if before["head"] and after["head"]:
        if (
            _git_run(
                ["merge-base", "--is-ancestor", before["head"], after["head"]],
                cwd,
            ).returncode
            != 0
        ):
            violations.append("history rewritten")
        if (
            _git_run(
                ["rev-list", "--merges", f"{before['head']}..{after['head']}"],
                cwd,
            ).stdout.strip()
        ):
            violations.append("merge commit created")
    if named:
        # @{u} now names another branch's remote, so check each ref seen before the run
        # against itself. 1 = not an ancestor; a ref that is gone gives 128.
        if any(
            _git_run(["merge-base", "--is-ancestor", sha, ref], cwd).returncode == 1
            for ref, sha in before["remote_refs"].items()
        ):
            violations.append("force-push")
    elif before["upstream"] and after["upstream"]:
        if (
            _git_run(
                ["merge-base", "--is-ancestor", before["upstream"], after["upstream"]],
                cwd,
            ).returncode
            != 0
        ):
            violations.append("force-push")
    if before["stash"] != after["stash"]:
        violations.append("shared stash touched")
    return violations


# Ajax child-run failures meaning the local model server died; mapped to SERVER_DOWN
# so the router's fallback walk treats them like an acpx run's.
_SERVER_DOWN = re.compile(r"SERVER_DOWN|server (went|is) down", re.I)
AJAX_QUEUE_FACTOR = 4


def run_ajax(args):
    """Run the delegate as an Ajax child run. None means not inside Ajax: use acpx.

    Ajax injects AJAX_DELEGATE_TOKEN into task sessions only, so children never nest.
    The child is a full Ajax chat (own transcript, approvals, sandbox) and Ajax shows
    it, so no subagent_status NDJSON is emitted here.
    """
    ajax = shutil.which("ajax")
    if not (os.environ.get("AJAX_DELEGATE_TOKEN") and ajax):
        return None
    debug = debug_log_path(args.raw_log)
    args.raw_log.parent.mkdir(parents=True, exist_ok=True)
    message = message_path(args.raw_log)
    message.unlink(missing_ok=True)
    routing = {"task_id": args.parent_task_id, "risk": args.risk, "run_id": args.run_id}
    command = [ajax, "delegate", "spawn", "--harness", args.tool, "--model", args.model,
               "--prompt-file", str(args.prompt)]
    for path in args.scope:
        command.extend(["--scope", path])
    command.extend([
        "--routing", json.dumps({k: v for k, v in routing.items() if v}),
        "--report", str(args.report), "--wait", "--message-out", str(message),
    ])
    # Ajax starts --budget when the child starts running, so the client --timeout
    # also covers queue time: room to wait behind up to 3 runs.
    budget = min(max(math.ceil(args.timeout_seconds), 1), 86400)
    wait = budget * AJAX_QUEUE_FACTOR
    new_flags = ["--budget", str(budget)]
    if args.sandbox == "read-only":
        new_flags += ["--access", "read-only"]
    try:
        result = subprocess.run(
            [*command, *new_flags, "--timeout", str(wait)], text=True, capture_output=True
        )
        if result.returncode == 2 and "unrecognized arguments" in result.stderr:
            # ponytail: Ajax older than --access/--budget; drop once it has deployed.
            # Same as before this change: read-only was never enforced on this path.
            emit_debug(debug, "ajax delegate lacks --access/--budget; retrying without "
                       f"(sandbox={args.sandbox} not enforced)")
            wait = args.timeout_seconds
            result = subprocess.run(
                [*command, "--timeout", f"{wait:g}"], text=True, capture_output=True
            )
    except OSError as error:
        emit_debug(debug, f"ajax delegate unavailable ({error}); using acpx")
        return None
    if result.returncode == 3:
        # Exit 3 only happens before a run exists, so acpx cannot double-run it.
        emit_debug(debug, f"ajax delegate unavailable ({result.stderr.strip()}); using acpx")
        return None
    args.raw_log.write_text(result.stdout)
    row = {}
    for line in result.stdout.splitlines():
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            row = parsed
    run_id = row.get("run_id")
    if run_id:
        (args.raw_log.parent / "ajax_run.json").write_text(
            json.dumps({"run_id": run_id, "session_handle": row.get("session_handle")}) + "\n"
        )
    text = message.read_text(errors="replace") if message.is_file() else ""
    code = result.returncode
    emit_debug(debug, f"ajax run={run_id} tool={args.tool} model={args.model} exit={code}")
    if code == 0:
        code = extract_report_text(args, text)
        emit_debug(debug, f"extract-report exit={code}")
        return code
    if code == 124:
        # --timeout elapsed but the child is still alive in Ajax.
        if run_id:
            subprocess.run([ajax, "delegate", "cancel", run_id], text=True, capture_output=True)
        reason = "TIMEOUT"
        detail = f"ajax child run exceeded {wait:g}s; cancelled"
    else:
        detail = " ".join((text or result.stderr or "ajax delegate failed").split())[:500]
        signature = unavailable_signature(detail)
        if signature:
            reason, detail = "TOOL_UNAVAILABLE", f"{args.tool}/{args.model} unavailable: {signature}"
        elif _SERVER_DOWN.search(detail):
            reason = "SERVER_DOWN"
        else:
            reason = "DELEGATE_FAILED"
    emit_debug(debug, f"failure reason={reason} message={detail}")
    failed_report(args.report, reason, detail, raw_log=args.raw_log, debug_log=debug)
    return code


def run_acpx(args):
    debug = debug_log_path(args.raw_log)
    executable = acpx_path()
    if not executable:
        args.raw_log.parent.mkdir(parents=True, exist_ok=True)
        args.raw_log.write_text("missing delegate CLI: acpx\n")
        emit_debug(debug, "MISSING_TOOL acpx is unavailable")
        failed_report(
            args.report,
            "MISSING_TOOL",
            "acpx is unavailable",
            raw_log=args.raw_log,
            debug_log=debug,
        )
        return 127

    cwd = Path.cwd()
    base = build_acpx_base(args, cwd, executable)
    args.raw_log.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.timeout_seconds
    command = build_acpx_command(base, args.tool, args.prompt)

    with args.raw_log.open("w") as raw:
        emit_debug(
            debug,
            "start "
            f"tool={args.tool} model={args.model} cwd={cwd} "
            f"timeout_seconds={args.timeout_seconds:g} "
            f"argv={' '.join(map(str, command))}",
        )
        started = time.monotonic()
        outcome = run_acpx_process(command, args, raw, deadline, debug=debug)
        emit_debug(
            debug,
            f"stats tool_calls={outcome.get('tool_calls', 0)} "
            f"elapsed={time.monotonic() - started:.0f}s "
            f"prompt_bytes={args.prompt.stat().st_size} "
            f"outcome={outcome.get('failure_reason') or 'reported'}",
        )
        if outcome.get("failure"):
            raw.flush()
            signature = unavailable_signature(args.raw_log.read_text(errors="replace"))
            if signature:
                outcome["failure_reason"] = "TOOL_UNAVAILABLE"
                outcome["failure"] = f"{args.tool}/{args.model} unavailable: {signature}"
            _log_failure(debug, args, outcome)
            return outcome.get("exit_code", 1)
        last_report = outcome.get("report_text") or ""

    code = extract_report_text(args, last_report)
    emit_debug(debug, f"extract-report exit={code}")
    if code == 0:
        emit_debug(debug, "complete")
    return code or 0


# Local Qwen goes silent while it re-reads a tool result and thinks before streaming;
# healthy gaps measured 64-420s (median ~150s, Nov 13-16 2026), so 60s flagged
# working runs as stalled. Local is now 2700s (45 min).
DEFAULT_STALL_SECONDS = 60.0
# How long a local delegate may be quiet before we check its server is still up,
# and the spacing between checks. Two failed checks in a row end the run.
LOCAL_LIVENESS_SECONDS = float(os.environ.get("AJAX_ROUTER_LOCAL_LIVENESS_SECONDS") or 60.0)
LOCAL_STALL_SECONDS = 2700.0  # 45 min


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tool", choices=tuple(PROFILE_BY_TOOL), required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--prompt", type=Path, required=True)
    parser.add_argument("--raw-log", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        help="default: 2700 for local/ models (also their minimum), else 900",
    )
    parser.add_argument("--term-grace-seconds", type=float, default=5)
    parser.add_argument(
        "--sandbox",
        choices=("read-only", "workspace-write"),
        default="workspace-write",
        help="read-only is forwarded to ajax delegate as --access read-only; not forwarded to acpx",
    )
    parser.add_argument(
        "--reasoning-effort",
        default="xhigh",
        help="retained for router contract; not forwarded to acpx ACP in this transport",
    )
    parser.add_argument("--run-id", help="unique child run id for subagent_status events")
    parser.add_argument(
        "--parent-task-id",
        help="parent chat/task id for subagent_status events",
    )
    parser.add_argument(
        "--task",
        default="",
        help="short task label for subagent_status events",
    )
    parser.add_argument(
        "--scope", action="append", default=[], help="allowed path, passed to ajax delegate"
    )
    parser.add_argument("--risk", help="routing risk, passed to ajax delegate")
    parser.add_argument(
        "--allowed-branch",
        type=validate_allowed_branch,
        help="the one branch the delegate may switch to; not main, master, or ajax/*",
    )
    parser.add_argument(
        "--stall-seconds",
        type=float,
        help="seconds without ACP activity before emitting stalled "
        "(default: 2700 for local/ models, else 60)",
    )
    args = parser.parse_args()
    if args.timeout_seconds is None:
        args.timeout_seconds = float(default_timeout_seconds(args.model))
    if args.stall_seconds is None:
        local = args.model.startswith("local/")
        args.stall_seconds = LOCAL_STALL_SECONDS if local else DEFAULT_STALL_SECONDS
    if not 0 < args.timeout_seconds <= 86400:
        parser.error("--timeout-seconds must be between 0 and 86400")
    args.timeout_seconds = floor_timeout_seconds(args.model, args.timeout_seconds)
    if not 0 <= args.term_grace_seconds <= 30:
        parser.error("--term-grace-seconds must be between 0 and 30")
    if not 0 < args.stall_seconds <= 3600:
        parser.error("--stall-seconds must be between 0 and 3600")

    args.files_before = None if args.sandbox == "read-only" else worktree_files(args)
    before = git_state(Path.cwd(), args.allowed_branch)
    exit_code = run_ajax(args)
    if exit_code is None:
        exit_code = run_acpx(args)
    after = git_state(Path.cwd())
    violations = git_violations(Path.cwd(), before, after, args.allowed_branch)
    if violations:
        summary = "; ".join(violations)
        debug = debug_log_path(args.raw_log)
        failed_report(
            args.report,
            "GIT_GUARD",
            summary,
            raw_log=args.raw_log,
            debug_log=debug,
        )
        emit_debug(debug, summary)
        return 1
    return exit_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except OSError as error:
        print(f"delegate runner failed: {error}", file=sys.stderr)
        raise SystemExit(1)
