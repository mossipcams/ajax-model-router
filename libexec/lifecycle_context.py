#!/usr/bin/env python3
"""Normalized execution context for thin router transactions."""

from __future__ import annotations

import json
from pathlib import Path

AGENTS = ("parent", "cursor", "codex", "pi", "claude")
RISKS = ("low", "medium", "high")

STAGES = (
    "before_execute",
    "snapshot",
    "execute",
    "after_execute",
    "log_outcome",
)

# Stages that spend model tokens; everything before must fail closed first.
TOKEN_STAGES = frozenset({"execute"})

REQUIRED_FIELDS = (
    "task_id",
    "agent",
    "model",
    "risk",
    "allowed_files",
    "acceptance",
    "working_directory",
    "snapshot_directory",
)

# Top-level prompt overrides that the prompt builder never reads.
UNSUPPORTED_PROMPT_FIELDS = ("prompt", "prompt_path", "prompt_file")

# Local (Swift/Qwen) runs take 10-25s per tool call when healthy; every 900s timeout
# was killed mid-work (idle <60s) at 14-54 calls, short of the 80-call budget.
# 2700s lets the budget, not the clock, end slow runs. See README "Calibrating Swift budgets".
DEFAULT_TIMEOUT_SECONDS = 900
LOCAL_TIMEOUT_SECONDS = 2700  # 45 min


def default_timeout_seconds(model):
    return LOCAL_TIMEOUT_SECONDS if model.startswith("local/") else DEFAULT_TIMEOUT_SECONDS


def floor_timeout_seconds(model, seconds):
    """Local runs never get less than the local default; other models keep the request."""
    return max(seconds, float(LOCAL_TIMEOUT_SECONDS)) if model.startswith("local/") else seconds


EVIDENCE_NAME = "evidence.json"
CONTEXT_STATE_NAME = "context.json"


class ContextError(ValueError):
    """Invalid or incomplete execution context."""


def _require_str(value, field):
    if not isinstance(value, str):
        raise ContextError(f"{field} must be a string")
    return value


def _require_str_list(value, field):
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ContextError(f"{field} must be a list of strings")
    return list(value)


def validate_allowed_branch(value):
    """The one branch a delegate may end on. ajax/* is refused: it can re-key an Ajax task."""
    name = _require_str(value, "allowed_branch")
    if not name.strip() or name in ("main", "master") or name.startswith("ajax/"):
        raise ContextError(f"allowed_branch must not be empty, main, master, or ajax/*: {name!r}")
    return name


def normalize_path(path, *, base=None):
    """Normalize to an absolute path; reject empty and parent escapes in relatives."""
    if isinstance(path, Path):
        candidate = path
        if not candidate.is_absolute():
            if ".." in candidate.parts:
                raise ContextError(f"unsafe relative path: {candidate}")
            root = Path(base) if base else Path.cwd()
            candidate = root / candidate
        return candidate.resolve()
    text = _require_str(path, "path").strip()
    if not text:
        raise ContextError("path must be non-empty")
    candidate = Path(text)
    if not candidate.is_absolute():
        if ".." in candidate.parts:
            raise ContextError(f"unsafe relative path: {text}")
        root = Path(base) if base else Path.cwd()
        candidate = root / candidate
    return candidate.resolve()


def normalize_allowed_files(paths, working_directory):
    """Return repo-relative POSIX paths under working_directory."""
    root = normalize_path(working_directory)
    normalized = []
    for raw in _require_str_list(paths, "allowed_files"):
        path = Path(raw)
        if path.is_absolute():
            try:
                relative = path.resolve().relative_to(root)
            except ValueError as error:
                raise ContextError(f"allowed file outside working_directory: {raw}") from error
        else:
            if ".." in path.parts:
                raise ContextError(f"unsafe allowed file path: {raw}")
            relative = path
        text = relative.as_posix()
        if not text or text == ".":
            raise ContextError(f"invalid allowed file path: {raw}")
        normalized.append(text)
    return sorted(set(normalized))


def empty_artifacts():
    return {
        "prompt_path": "",
        "raw_log": "",
        "report_path": "",
        "delegate_output": {},
        "verification_results": [],
        "scope_violations": [],
        "changed_files": [],
        "delta_json": "",
        "delta_patch": "",
        "token_usage": "UNKNOWN",
        "provider_metadata": {},
        "fallback_attempts": [],
    }


def load_context(path):
    path = Path(path)
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ContextError(f"invalid context JSON: {error}") from error
    return validate_context(data)


def validate_context(data):
    if not isinstance(data, dict):
        raise ContextError("context must be a JSON object")
    missing = [field for field in REQUIRED_FIELDS if field not in data]
    if missing:
        raise ContextError(f"missing required fields: {', '.join(missing)}")

    ctx = {field: data[field] for field in REQUIRED_FIELDS}
    ctx["task_id"] = _require_str(ctx["task_id"], "task_id").strip()
    if not ctx["task_id"]:
        raise ContextError("task_id must be non-empty")

    agent = _require_str(ctx["agent"], "agent").strip().lower()
    if agent not in AGENTS:
        raise ContextError(f"agent must be one of {AGENTS}")
    ctx["agent"] = agent

    risk = _require_str(ctx["risk"], "risk").strip().lower()
    if risk not in RISKS:
        raise ContextError(f"risk must be one of {RISKS}")
    ctx["risk"] = risk

    ctx["model"] = _require_str(ctx["model"], "model")
    if agent != "parent" and not ctx["model"].strip():
        raise ContextError("model must be non-empty for non-parent agents")
    if not ctx["model"].strip():
        ctx["model"] = "NONE"

    working = normalize_path(ctx["working_directory"])
    ctx["working_directory"] = str(working)
    snapshot = normalize_path(ctx["snapshot_directory"], base=working)
    ctx["snapshot_directory"] = str(snapshot)
    ctx["allowed_files"] = normalize_allowed_files(ctx["allowed_files"], working)
    ctx["acceptance"] = _require_str_list(ctx["acceptance"], "acceptance")

    for key in (
        "user_request",
        "fallback",
        "tool",
        "repository_id",
        "requested_agent",
        "gate_result",
        "failure_classification",
        "duration_seconds",
        "sandbox",
        "reasoning_effort",
        "outcome_log",
    ):
        if key in data and data[key] is not None:
            ctx[key] = _require_str(data[key], key)

    # The dispatch prompt is built only from these fields; a caller-supplied prompt
    # file would otherwise be silently ignored, so reject it outright.
    for key in UNSUPPORTED_PROMPT_FIELDS:
        if key in data:
            raise ContextError(
                f"{key} is not supported; put caller instructions in `instructions` "
                "and REVISE findings in `revision_findings`"
            )
    if data.get("instructions") is not None:
        ctx["instructions"] = _require_str(data["instructions"], "instructions")
    if data.get("allowed_branch") is not None:
        ctx["allowed_branch"] = validate_allowed_branch(data["allowed_branch"])
    for key in ("verify", "revision_findings", "fallback_chain"):
        if key in data and data[key] is not None:
            ctx[key] = _require_str_list(data[key], key)

    ctx.setdefault("verify", [])
    ctx.setdefault("instructions", "")
    ctx.setdefault("revision_findings", [])
    ctx.setdefault("fallback_chain", [])
    ctx.setdefault("user_request", "")
    ctx.setdefault("fallback", "STOP")
    ctx.setdefault("tool", ctx["agent"] if ctx["agent"] != "parent" else "")
    ctx.setdefault("requested_agent", ctx["agent"])
    ctx.setdefault("retry_count", int(data.get("retry_count", 0)))
    if not isinstance(ctx["retry_count"], int) or ctx["retry_count"] < 0:
        raise ContextError("retry_count must be a non-negative integer")

    ctx.setdefault("status", data.get("status", "NEW"))
    ctx.setdefault("completed_stages", list(data.get("completed_stages", [])))
    if not isinstance(ctx["completed_stages"], list):
        raise ContextError("completed_stages must be a list")

    artifacts = empty_artifacts()
    incoming = data.get("artifacts") or {}
    if not isinstance(incoming, dict):
        raise ContextError("artifacts must be an object")
    artifacts.update({key: incoming[key] for key in artifacts if key in incoming})
    ctx["artifacts"] = artifacts

    timeout = data.get("timeout_seconds", default_timeout_seconds(ctx["model"]))
    if not isinstance(timeout, (int, float)) or not 0 < float(timeout) <= 86400:
        raise ContextError("timeout_seconds must be between 0 and 86400")
    ctx["timeout_seconds"] = float(timeout)

    return ctx


def save_context(ctx, path=None):
    path = Path(path or Path(ctx["snapshot_directory"]) / CONTEXT_STATE_NAME)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(ctx, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)
    return path


def evidence_path(ctx):
    return Path(ctx["snapshot_directory"]) / EVIDENCE_NAME


def load_evidence(ctx):
    path = evidence_path(ctx)
    if not path.exists():
        return {"version": 1, "root": ctx["working_directory"], "artifacts": {}}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ContextError(f"invalid evidence index: {error}") from error
    if not isinstance(data, dict):
        raise ContextError("evidence index must be an object")
    data.setdefault("version", 1)
    data.setdefault("root", ctx["working_directory"])
    data.setdefault("artifacts", {})
    return data


def save_evidence(ctx, evidence):
    path = evidence_path(ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)
    return path


def artifact_fresh(evidence, name, *, root, path):
    """True when a recorded deterministic artifact still points at a usable file."""
    entry = (evidence.get("artifacts") or {}).get(name)
    if not entry:
        return False
    if Path(entry.get("root") or "").resolve() != Path(root).resolve():
        return False
    recorded = entry.get("path")
    if not recorded or Path(recorded).resolve() != Path(path).resolve():
        return False
    return Path(recorded).is_file()


def record_artifact(evidence, name, *, root, path, meta=None):
    evidence.setdefault("artifacts", {})[name] = {
        "root": root,
        "path": str(path),
        "meta": meta or {},
    }
    return evidence


def stage_index(name):
    try:
        return STAGES.index(name)
    except ValueError as error:
        raise ContextError(f"unknown stage: {name}") from error
