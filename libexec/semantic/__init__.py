"""Semantic routing — local GLiNER sensor.

Pipeline: facts → hard constraints (eligibility) → optional sensor decision
over eligible routes → deterministic policy → decision, explanation,
execution. Sensor failure never blocks routing.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from semantic.analyzer import (
    DisabledSemanticAnalyzer,
    GlinerAnalyzer,
    SemanticAnalyzer,
    TaskAnalysisInput,
    analyze_with_fallback,
    create_analyzer,
)
from semantic.config import SemanticConfig, load_semantic_config
from semantic.context import (
    derive_context_requirements,
    derive_execution_scope,
    derive_execution_verify,
)
from semantic.explain import build_execution_block, build_explanation
from semantic.facts import RoutingFacts, collect_facts
from semantic.policy import (
    REGISTRY,
    RoutingDecision,
    eligible_routes,
    has_hard_override,
    select_route,
)
from semantic.schema import RouteDecision

__all__ = [
    "DisabledSemanticAnalyzer",
    "GlinerAnalyzer",
    "RoutingDecision",
    "RoutingFacts",
    "RouteDecision",
    "SemanticAnalyzer",
    "SemanticConfig",
    "TaskAnalysisInput",
    "analyze_task_main",
    "analyze_with_fallback",
    "build_execution_block",
    "build_explanation",
    "collect_facts",
    "create_analyzer",
    "derive_context_requirements",
    "derive_execution_scope",
    "derive_execution_verify",
    "eligible_routes",
    "has_hard_override",
    "load_semantic_config",
    "run_analyze_task",
    "select_route",
]


def _parse_cli_args(argv=None):
    parser = argparse.ArgumentParser(description="Semantic task analysis and routing.")
    parser.add_argument("--input", type=Path, help="JSON input file (default: stdin)")
    parser.add_argument(
        "--execution",
        action="store_true",
        help="Print only the EXECUTION block (what the parent copies)",
    )
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    return parser.parse_args(argv)


def _load_cli_payload(args) -> dict:
    if args.input:
        return json.loads(args.input.read_text())
    if not sys.stdin.isatty():
        text = sys.stdin.read()
        if text.strip():
            return json.loads(text)
    return {}


def run_analyze_task(
    payload: dict | None = None,
    *,
    analyzer: SemanticAnalyzer | None = None,
    config: SemanticConfig | None = None,
) -> dict:
    """Facts → eligibility → optional sensor → policy → decision + explanation.

    The sensor is only consulted when no hard override applies and at least
    two routes remain eligible; otherwise deterministic routing runs directly.
    """
    payload = payload or {}
    facts = collect_facts(payload)
    cfg = config or load_semantic_config()
    if analyzer is None:
        analyzer = create_analyzer(cfg)
    eligible = eligible_routes(facts)

    sensor: RouteDecision | None = None
    fallback_reason: str | None = None
    analysis_source = "deterministic"
    if has_hard_override(facts):
        analysis_source = "skipped_hard_override"
    elif len(eligible) <= 1:
        analysis_source = "skipped_single_eligible"
    else:
        task_input = TaskAnalysisInput(
            user_request=facts.user_request,
            facts=facts,
            eligible_routes=eligible,
        )
        sensor, fallback_reason, analysis_source = analyze_with_fallback(
            analyzer, task_input
        )

    decision = select_route(
        facts,
        sensor=sensor,
        sensor_fallback_reason=fallback_reason,
        confidence_threshold=cfg.confidence_threshold,
    )
    context = derive_context_requirements(sensor, facts)
    explanation = build_explanation(
        facts=facts,
        decision=decision,
        context=context,
        sensor=sensor,
        fallback_reason=fallback_reason,
        analysis_source=analysis_source,
    )
    return {
        "decision": decision.to_dict(),
        "explanation": explanation,
        "execution": build_execution_block(
            decision=decision,
            context=context,
            facts=facts,
        ),
    }


# Never picked as a default, fallback, or retry; an explicit model ask still works.
SWITCHED_OFF_ROUTES = {"HAIKU"}


def _known_down_routes() -> set[str]:
    """Registry keys that are down: live probe for local routes, cache for the rest.

    The local probe runs first and records its result, so a QWEN that came back
    up clears a stale cached failure, and one that went down is skipped now
    instead of after a failed dispatch.
    """
    import route_health

    route_health.refresh_local()
    down = route_health.unavailable()
    return {key for key, pair in REGISTRY.items() if "/".join(pair) in down}


def analyze_task_main(argv=None) -> int:
    """CLI entry: facts → eligibility → optional sensor → policy → JSON output."""
    args = _parse_cli_args(argv)
    payload = _load_cli_payload(args)
    payload["unavailable_routes"] = sorted(
        set(payload.get("unavailable_routes") or []) | _known_down_routes() | SWITCHED_OFF_ROUTES
    )
    output = run_analyze_task(payload)
    if args.execution:
        output = output["execution"]
    indent = 2 if args.pretty else None
    print(json.dumps(output, indent=indent, sort_keys=True))
    return 0
