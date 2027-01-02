"""Deterministic specialist playbooks for OMONUX CYBER.

Each playbook coordinates a sequence of narrowly-scoped, local-only specialist
agents. The agents are deterministic roles that invoke the existing analysis
engines in ``cyber_analysis`` — there is no autonomous execution, no shell,
no network and no external target interaction. Model planning, when configured,
is advisory only and is sanitized against this module's local tool allowlist.
"""
from __future__ import annotations

import time
from typing import Any

from . import cyber_analysis as analysis
from . import cyber_triage as triage

# ---------------------------------------------------------------------------
# Specialist roster. Every tool listed here is a local pure function.
# ---------------------------------------------------------------------------
AGENTS: dict[str, dict[str, Any]] = {
    "coordinator": {
        "name": "coordinator",
        "title": "Intake coordinator",
        "role": "Bounds the evidence, classifies the request and selects specialist stages.",
        "allowed_tools": ["intake-normalizer"],
    },
    "static_analyst": {
        "name": "static_analyst",
        "title": "Static code analyst",
        "role": "Runs the deterministic defensive code ruleset and rule packs over supplied source.",
        "allowed_tools": ["static-code-review"],
    },
    "config_analyst": {
        "name": "config_analyst",
        "title": "Configuration analyst",
        "role": "Reviews supplied configuration or local workspace posture flags without exposing values.",
        "allowed_tools": ["config-posture-review"],
    },
    "dependency_analyst": {
        "name": "dependency_analyst",
        "title": "Supply-chain analyst",
        "role": "Evaluates dependency pinning, provenance and insecure package sources.",
        "allowed_tools": ["dependency-manifest-review"],
    },
    "incident_analyst": {
        "name": "incident_analyst",
        "title": "Incident triage analyst",
        "role": "Extracts indicators, timestamps and suspicious sequences from supplied logs.",
        "allowed_tools": ["incident-log-triage"],
    },
    "threat_analyst": {
        "name": "threat_analyst",
        "title": "Threat-intelligence analyst",
        "role": "Extracts local indicators and provides offline validation guidance.",
        "allowed_tools": ["threat-intel-enrichment"],
    },
    "architecture_analyst": {
        "name": "architecture_analyst",
        "title": "Security architecture reviewer",
        "role": "Maps architecture descriptions to defensive control checklists.",
        "allowed_tools": ["architecture-checklist"],
    },
    "detection_engineer": {
        "name": "detection_engineer",
        "title": "Detection engineer",
        "role": "Drafts log sources, high-value detections and alert routing.",
        "allowed_tools": ["monitoring-plan"],
    },
    "lab_mentor": {
        "name": "lab_mentor",
        "title": "Controlled lab mentor",
        "role": "Recommends isolated, authorized lab exercises with defensive lessons.",
        "allowed_tools": ["lab-guidance"],
    },
    "quality_reviewer": {
        "name": "quality_reviewer",
        "title": "Quality reviewer",
        "role": "Validates finding fields, deduplicates by fingerprint and assigns risk scores.",
        "allowed_tools": ["finding-validator"],
    },
    "report_writer": {
        "name": "report_writer",
        "title": "Report writer",
        "role": "Assembles the prioritized report with coverage and remediation guidance.",
        "allowed_tools": ["report-writer"],
    },
}

_LOCAL_ENGINES: dict[str, Any] = {
    "static-code-review": analysis.scan_code,
    "config-posture-review": analysis.scan_config,
    "dependency-manifest-review": analysis.analyze_dependencies,
    "incident-log-triage": analysis.analyze_incident,
    "threat-intel-enrichment": analysis.analyze_threat_intel,
    "architecture-checklist": analysis.architecture_review,
    "monitoring-plan": analysis.monitoring_design,
    "lab-guidance": analysis.lab_guidance,
}

# Tools that model planning is permitted to reference. Anything else is dropped.
ALLOWED_LOCAL_TOOLS: frozenset[str] = frozenset(
    {
        "intake-normalizer",
        "finding-validator",
        "report-writer",
        "static-code-review",
        "config-posture-review",
        "dependency-manifest-review",
        "incident-log-triage",
        "threat-intel-enrichment",
        "architecture-checklist",
        "monitoring-plan",
        "lab-guidance",
    }
)

_LOCAL_LIMITATIONS = (
    "Local, defensive analysis only; no external systems were contacted.",
    "Pattern-based checks are not compiler-grade SAST and can miss logic flaws.",
    "Findings describe supplied text, not the live state of any deployed system.",
)


def _stages(
    engine_stages: list[tuple[str, str, str, str, str]],
    *,
    title: str,
    approach: str,
    intent_override: str = "",
) -> dict[str, Any]:
    """Build a playbook dict from (agent, tool, action, detail, intent) stages."""
    stages: list[dict[str, str]] = [
        {
            "agent": "coordinator",
            "action": "Scope intake and normalize evidence",
            "tool": "intake-normalizer",
            "detail": "Bound input size, strip no user data, and mark the request as untrusted evidence.",
            "intent": "",
        }
    ]
    for agent, tool, action, detail, intent in engine_stages:
        stages.append(
            {"agent": agent, "action": action, "tool": tool, "detail": detail, "intent": intent}
        )
    stages.extend(
        [
            {
                "agent": "quality_reviewer",
                "action": "Validate, deduplicate and prioritize findings",
                "tool": "finding-validator",
                "detail": "Normalize evidence, dedupe by stable fingerprint and assign deterministic risk scores.",
                "intent": "",
            },
            {
                "agent": "report_writer",
                "action": "Compose the defensive report",
                "tool": "report-writer",
                "detail": "Render findings, coverage, limitations and remediations for owner review.",
                "intent": "",
            },
        ]
    )
    intents = [stage[4] for stage in engine_stages if len(stage) > 4 and stage[4]]
    if intent_override:
        primary_intent = intent_override
    elif not intents:
        primary_intent = "general_question"
    elif len(set(intents)) == 1:
        primary_intent = intents[0]
    else:
        primary_intent = "composite_review"
    return {
        "id": "",
        "title": title,
        "intent": primary_intent,
        "approach": approach,
        "description": approach,
        "stages": stages,
        "engine_intents": list(dict.fromkeys(intents)),
        "agents": list(dict.fromkeys(stage["agent"] for stage in stages)),
        "tools": list(dict.fromkeys(stage["tool"] for stage in stages)),
        "safety": "Deterministic local-only stages. No active scanning, exploitation or shell execution.",
    }


def _build_playbooks() -> list[dict[str, Any]]:
    definitions = [
        (
            "general-guidance",
            "general_question",
            "Defensive cybersecurity guidance",
            "Route a general security question without running an analysis engine or contacting any system.",
            [],
        ),
        (
            "code-security-review",
            "code_review",
            "Static source-code security review",
            "Review supplied source with defensive pattern rules, extended rule packs and deterministic quality checks.",
            [("static_analyst", "static-code-review", "Run static defensive code review", "Scan supplied code with built-in and custom defensive rules.", "code_review")],
        ),
        (
            "configuration-hardening",
            "config_review",
            "Configuration security review",
            "Review supplied configuration text or the local workspace posture with redaction of every value.",
            [("config_analyst", "config-posture-review", "Evaluate configuration posture", "Check cookies, debug flags, CORS, TLS and secret placeholders.", "config_review")],
        ),
        (
            "supply-chain-review",
            "dependency_analysis",
            "Dependency and supply-chain review",
            "Parse dependency manifests for pinning, URL sources and insecure package indexes.",
            [("dependency_analyst", "dependency-manifest-review", "Review dependency manifests", "Assess pinning, provenance and insecure package sources.", "dependency_analysis")],
        ),
        (
            "incident-triage",
            "incident_support",
            "Incident investigation support",
            "Extract indicators, timestamps and suspicious sequences from supplied logs.",
            [("incident_analyst", "incident-log-triage", "Triage supplied incident logs", "Parse indicators and possible failure-then-success patterns.", "incident_support")],
        ),
        (
            "threat-intel-review",
            "threat_intel",
            "Threat-intelligence indicator review",
            "Extract local indicators and provide offline validation guidance.",
            [("threat_analyst", "threat-intel-enrichment", "Extract and contextualize indicators", "Detect IPs, domains, hashes and CVE references without external lookups.", "threat_intel")],
        ),
        (
            "architecture-review",
            "architecture_review",
            "Security architecture review",
            "Map an architecture description to a defensive control checklist and priorities.",
            [("architecture_analyst", "architecture-checklist", "Assess architecture controls", "Check authentication, authorization, secrets, data protection and resilience.", "architecture_review")],
        ),
        (
            "monitoring-design",
            "monitoring_design",
            "Security monitoring design",
            "Draft log sources, detections and alert routing for a small operations team.",
            [("detection_engineer", "monitoring-plan", "Draft monitoring and detection plan", "Propose redacted log sources, high-value detections and routing.", "monitoring_design")],
        ),
        (
            "controlled-lab",
            "lab_training",
            "Controlled security lab guidance",
            "Select isolated, authorized lab exercises and defensive lessons.",
            [("lab_mentor", "lab-guidance", "Match isolated lab exercises", "Recommend local intentionally vulnerable environments only.", "lab_training")],
        ),
        (
            "comprehensive-local-review",
            "composite_review",
            "Comprehensive local defensive review",
            "Run code, configuration and dependency specialists over the same supplied evidence in one coordinated campaign.",
            [
                ("static_analyst", "static-code-review", "Run static defensive code review", "Scan supplied text with built-in and custom defensive code rules.", "code_review"),
                ("config_analyst", "config-posture-review", "Evaluate configuration posture", "Check configuration flags and embedded secrets in the supplied text.", "config_review"),
                ("dependency_analyst", "dependency-manifest-review", "Review dependency manifests", "Assess dependency pinning, provenance and package sources.", "dependency_analysis"),
            ],
        ),
    ]
    playbooks: list[dict[str, Any]] = []
    for ident, intent, title, approach, engine_stages in definitions:
        playbook = _stages(
            engine_stages,
            title=title,
            approach=approach,
            intent_override=intent if not engine_stages else "",
        )
        playbook["id"] = ident
        playbook["tags"] = [ident.replace("-", " ")]
        playbooks.append(playbook)
    return playbooks


PLAYBOOKS: list[dict[str, Any]] = _build_playbooks()
_BY_ID = {playbook["id"]: playbook for playbook in PLAYBOOKS}
_BY_INTENT = {
    playbook["intent"]: playbook
    for playbook in PLAYBOOKS
    if playbook["id"] not in ("comprehensive-local-review",)
}


def list_playbooks() -> list[dict[str, Any]]:
    """Return public playbook metadata (no executable references)."""
    result = []
    for playbook in PLAYBOOKS:
        result.append(
            {
                "id": playbook["id"],
                "title": playbook["title"],
                "intent": playbook["intent"],
                "description": playbook["description"],
                "agents": [AGENTS[name] for name in playbook["agents"]],
                "agent_names": playbook["agents"],
                "stages": [
                    {k: stage[k] for k in ("agent", "action", "tool", "detail")} for stage in playbook["stages"]
                ],
                "tools": playbook["tools"],
                "engine_intents": playbook["engine_intents"],
                "safety": playbook["safety"],
            }
        )
    return result


def list_agents() -> list[dict[str, Any]]:
    return [dict(agent) for agent in AGENTS.values()]


def get_playbook(playbook_id: str) -> dict[str, Any] | None:
    return _BY_ID.get((playbook_id or "").strip())


def playbook_for_intent(intent: str) -> dict[str, Any]:
    return _BY_INTENT.get(intent) or _BY_ID["general-guidance"]


def plan_playbook(playbook: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": playbook["title"],
        "summary": playbook["description"],
        "approach": playbook["description"],
        "steps": [
            {
                "title": stage["action"],
                "tool": stage["tool"],
                "detail": f"{AGENTS[stage['agent']]['title']}: {stage['detail']}",
                "agent": stage["agent"],
            }
            for stage in playbook["stages"]
        ],
        "tools": list(playbook["tools"]),
        "playbook_id": playbook["id"],
        "agents": list(playbook["agents"]),
        "intent": playbook["intent"],
        "source": "deterministic playbook",
    }


def _merge_details(engine_results: list[dict[str, Any]]) -> dict[str, Any]:
    if not engine_results:
        return {
            "mode": "guidance",
            "note": "No deterministic engine stages were executed for this playbook.",
        }
    if len(engine_results) == 1:
        details = dict(engine_results[0].get("details") or {})
        details.setdefault("note", "")
        return details
    merged: dict[str, Any] = {
        "mode": "composite local review",
        "engines": {},
        "note": "Multiple local specialist engines reviewed the same supplied evidence.",
    }
    for result in engine_results:
        intent = str(result.get("intent") or "engine")
        merged["engines"][intent] = result.get("details") or {}
        sub = result.get("details") or {}
        if isinstance(sub.get("checks"), list) and "checks" not in merged:
            merged["checks"] = sub["checks"]
        if isinstance(sub.get("labs"), list) and "labs" not in merged:
            merged["labs"] = sub["labs"]
    return merged


def execute_playbook(
    objective: str,
    playbook_id: str | None = None,
    *,
    intent: str | None = None,
) -> dict[str, Any]:
    """Execute one deterministic playwright-style campaign locally.

    Returns a result dict similar to ``cyber_analysis.execute_intent`` plus
    ``plan``, ``agent_events``, ``coverage`` and ``playbook`` metadata.
    """
    text = objective or ""
    playbook = get_playbook(playbook_id or "") if playbook_id else None
    if playbook is None:
        playbook = playbook_for_intent(intent or analysis.classify_intent(text)[0])

    started = time.monotonic()
    events: list[dict[str, Any]] = []
    seq = 0

    def emit(agent: str, action: str, status: str, detail: str) -> None:
        nonlocal seq
        seq += 1
        events.append(
            {
                "seq": seq,
                "agent": agent,
                "role": AGENTS.get(agent, {}).get("title", agent),
                "action": action,
                "status": status,
                "detail": analysis.redact(detail, 500),
            }
        )

    bounded = text[: analysis.MAX_INPUT_CHARS]
    line_count = len(bounded.splitlines())
    emit(
        "coordinator",
        "Scope intake and normalize evidence",
        "completed",
        f"Playbook '{playbook['id']}' selected; {len(bounded)} character(s), {line_count} line(s) bounded for local analysis.",
    )

    raw_findings: list[dict[str, Any]] = []
    engine_results: list[dict[str, Any]] = []
    engine_summaries: list[str] = []
    failed_stages = 0
    rules_evaluated = 0
    files_or_sources = 0

    # Execute the engine stages in declared order; each stage is a local pure engine.
    for stage in playbook["stages"]:
        tool = stage["tool"]
        if tool not in _LOCAL_ENGINES:
            continue
        engine_intent = stage.get("intent") or playbook["intent"]
        try:
            result = analysis.execute_intent(engine_intent, text)
        except Exception as exc:  # defensive: report safely, never execute anything else
            failed_stages += 1
            emit(stage["agent"], stage["action"], "failed", f"Local engine error: {type(exc).__name__}")
            continue
        result = dict(result or {})
        result["intent"] = engine_intent
        findings = [f for f in (result.get("findings") or []) if isinstance(f, dict)]
        raw_findings.extend(findings)
        engine_results.append(result)
        summary = str(result.get("summary") or "")
        if summary:
            engine_summaries.append(summary)
        details = result.get("details") or {}
        try:
            rules_evaluated += int(details.get("rules_evaluated") or 0)
        except Exception:
            pass
        if details:
            files_or_sources += 1
        emit(
            stage["agent"],
            stage["action"],
            "completed",
            f"{summary} ({len(findings)} finding(s))",
        )

    # Quality stage: validate, deduplicate and score.
    findings = triage.dedupe_findings(raw_findings, playbook["intent"])
    deduplicated = max(0, len(raw_findings) - len(findings))
    for finding in findings:
        finding["intent"] = finding.get("intent") or playbook["intent"]
    emit(
        "quality_reviewer",
        "Validate, deduplicate and prioritize findings",
        "completed",
        f"{len(raw_findings)} raw finding(s) → {len(findings)} unique finding(s) after fingerprint deduplication; deterministic risk scores assigned.",
    )
    emit(
        "report_writer",
        "Compose the defensive report",
        "completed",
        f"Report assembled with {len(findings)} finding(s), {len(events)} agent event(s) and explicit local-analysis limitations.",
    )

    details = _merge_details(engine_results)
    if not details.get("note") and not engine_results:
        details["note"] = "No local analysis engine was required for this request."
    if elapsed_ms := int((time.monotonic() - started) * 1000):
        details["analysis_duration_ms"] = elapsed_ms

    coverage = {
        "playbook_id": playbook["id"],
        "stages_planned": len(playbook["stages"]),
        "stages_completed": len(playbook["stages"]) - failed_stages,
        "stages_failed": failed_stages,
        "input_chars": len(bounded),
        "input_lines": line_count,
        "engine_sources": files_or_sources,
        "rules_evaluated": rules_evaluated,
        "findings_raw": len(raw_findings),
        "findings_reported": len(findings),
        "findings_deduplicated": deduplicated,
        "limitations": list(_LOCAL_LIMITATIONS),
    }
    details["coverage"] = coverage
    details["agent_events"] = events
    details["playbook_id"] = playbook["id"]

    summary = " ".join(engine_summaries).strip() or "No deterministic findings were required for this request."
    if len(engine_summaries) > 1:
        summary = f"{len(engine_results)} local engines reviewed the evidence. {summary}"

    plan = plan_playbook(playbook)
    return {
        "findings": findings,
        "summary": summary,
        "details": details,
        "plan": plan,
        "playbook": {"id": playbook["id"], "title": playbook["title"], "intent": playbook["intent"]},
        "agent_events": events,
        "coverage": coverage,
    }
