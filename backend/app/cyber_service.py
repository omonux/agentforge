"""OMONUX CYBER orchestration service.

Coordinates conversation memory, deterministic analysis, optional model
planning/synthesis, task history, reports, executions, the reused CyberLab
tool registry and the authorized-target gate.
"""
from __future__ import annotations

import time
from typing import Any

from . import (
    cyber_ai,
    cyber_analysis as analysis,
    cyber_interop,
    cyber_playbooks,
    cyber_rulepacks,
    cyber_store as store,
    cyber_triage,
)

CAPABILITIES = [
    "Source-code security review (static defensive ruleset)",
    "Configuration and security-posture review",
    "Dependency and supply-chain manifest analysis",
    "Security architecture review checklist",
    "Threat-intelligence indicator extraction and guidance",
    "Incident log triage and timeline support",
    "Security monitoring and detection design",
    "Controlled lab exercises and methodology",
    "Deterministic multi-agent specialist playbooks with agent transcripts",
    "Cross-report finding lifecycle, triage and risk scoring",
    "Markdown, JSON, SARIF 2.1.0 and agent-skill report exports",
    "Offline CLI for CI-friendly local scans",
    "Extensible declarative rule packs",
    "Report generation and task history",
]


def sync_cyberlab() -> None:
    """Point the reused CyberLab modules at the same database as AgentForge."""
    try:
        from . import cyberlab_schema
        from .main import DB

        if str(cyberlab_schema.DB) != str(DB):
            cyberlab_schema.DB = DB
            cyberlab_schema._SCHEMA_READY = False
        cyberlab_schema.ensure_schema()
    except Exception:
        pass


def _audit(action: str, **kwargs: Any) -> None:
    try:
        sync_cyberlab()
        from . import cyberlab_schema

        cyberlab_schema.audit(action, **kwargs)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Reused CyberLab registry and authorized targets
# ---------------------------------------------------------------------------
def tool_registry() -> dict[str, Any]:
    sync_cyberlab()
    from . import cyberlab_kali, cyberlab_tools

    cyberlab_tools.seed_tools()
    kali_online = False
    try:
        kali_online = cyberlab_kali.bridge_online()
    except Exception:
        kali_online = False
    tools = cyberlab_tools.registry(kali_online=kali_online)
    categories: dict[str, int] = {}
    for tool in tools:
        categories[tool["category"]] = categories.get(tool["category"], 0) + 1
    return {
        "tools": tools,
        "categories": [{"category": key, "count": value} for key, value in sorted(categories.items())],
        "total": len(tools),
        "available": sum(1 for t in tools if (t.get("availability") or {}).get("status") == "available"),
        "kali_bridge_online": kali_online,
        "source": "existing CyberLab tool registry (not duplicated)",
        "permission_model": "Deterministic gates: active probes require an authorized target; destructive tools also require explicit exploitation opt-in.",
        "execution_note": "OMONUX CYBER chat performs local defensive analysis only. External scanning tools are inventoried here and are not executed from chat.",
    }


def list_targets() -> list[dict[str, Any]]:
    sync_cyberlab()
    from . import cyberlab_targets

    return cyberlab_targets.list_targets()


def create_target(
    *,
    label: str,
    target: str,
    target_type: str,
    scope_notes: str = "",
    rate_limit_per_minute: int = 60,
    max_concurrency: int = 4,
    allow_active_scan: bool = True,
) -> dict[str, Any]:
    sync_cyberlab()
    from . import cyberlab_targets

    project_id = cyberlab_targets.ensure_default_project()
    created = cyberlab_targets.create_target(
        project_id=project_id,
        label=label,
        target=target,
        target_type=target_type,
        authorization=cyberlab_targets.AUTH_UNVERIFIED,
        scope_notes=scope_notes,
        rate_limit_per_minute=rate_limit_per_minute,
        max_concurrency=max_concurrency,
        allow_active_scan=allow_active_scan,
        allow_exploitation=False,
    )
    _audit("cyber.target.registered", entity_type="target", entity_id=created.get("id", ""), detail=f"{created.get('target', '')} (unverified)")
    return created


def authorize_target(ident: str, *, evidence: str, expires: str = "") -> dict[str, Any]:
    sync_cyberlab()
    from . import cyberlab_targets

    result = cyberlab_targets.authorize_target(ident, evidence=evidence, expires=expires, actor="owner")
    _audit("cyber.target.authorized", entity_type="target", entity_id=ident, detail="Authorization evidence recorded by owner")
    return result


def revoke_target(ident: str, *, reason: str = "") -> dict[str, Any]:
    sync_cyberlab()
    from . import cyberlab_targets

    result = cyberlab_targets.revoke_target(ident, reason=reason, actor="owner")
    _audit("cyber.target.revoked", entity_type="target", entity_id=ident, detail=reason[:300])
    return result


def delete_target(ident: str) -> bool:
    sync_cyberlab()
    from . import cyberlab_targets

    existing = cyberlab_targets.get_target(ident)
    if not existing:
        raise KeyError(f"Target '{ident}' was not found.")
    cyberlab_targets.delete_target(ident)
    _audit("cyber.target.deleted", entity_type="target", entity_id=ident)
    return True


def scope_summary() -> dict[str, Any]:
    sync_cyberlab()
    from . import cyberlab_targets

    try:
        return cyberlab_targets.scope_summary()
    except Exception:
        return {"total": 0, "authorized": 0}


def lab_catalog() -> dict[str, Any]:
    return {
        "labs": list(analysis.LAB_CATALOG),
        "safety_policy": [
            "Only test systems you own or have written authorization to test.",
            "Use isolated local labs (OWASP Juice Shop, DVWA, PortSwigger Academy, isolated Docker networks).",
            "OMONUX CYBER does not execute arbitrary-target attack activity from chat.",
        ],
    }


def playbook_catalog() -> dict[str, Any]:
    return {
        "playbooks": cyber_playbooks.list_playbooks(),
        "agents": cyber_playbooks.list_agents(),
        "allowed_local_tools": sorted(cyber_playbooks.ALLOWED_LOCAL_TOOLS),
        "execution_model": "Deterministic local specialist stages with persisted agent transcript. Model planning is advisory and constrained to allowed local tools.",
        "safety": "No shell, network, active scanning or exploitation capability.",
    }


def rulepack_catalog() -> dict[str, Any]:
    return cyber_rulepacks.list_rulepacks()


def findings_overview(limit: int = 100, status: str = "", severity: str = "", search: str = "") -> dict[str, Any]:
    findings = store.list_findings(limit, status=status, severity=severity, search=search)
    return {
        "findings": findings,
        "summary": store.findings_summary(),
        "filters": {"status": status, "severity": severity, "search": search, "limit": limit},
    }


def triage_finding(ident: str, *, status: str, note: str | None = None) -> dict[str, Any]:
    updated = store.update_finding(ident, status=status, note=note)
    if not updated:
        raise KeyError("Finding not found.")
    _audit("cyber.finding.triaged", entity_type="finding", entity_id=ident, detail=f"status={updated.get('status')}")
    return updated


def export_report(ident: str, fmt: str = "markdown") -> dict[str, Any]:
    report = store.get_report(ident)
    if not report:
        raise KeyError("Report not found.")
    fmt = (fmt or "markdown").lower()
    if fmt == "skill":
        envelope = cyber_interop.skill_export(report)
    else:
        envelope = cyber_triage.report_export(report, fmt)
    envelope["report_id"] = report["id"]
    envelope["title"] = report["title"]
    return envelope


def interop_status() -> dict[str, Any]:
    return cyber_interop.interop_status()


# ---------------------------------------------------------------------------
# Status snapshot
# ---------------------------------------------------------------------------
def status() -> dict[str, Any]:
    store.ensure_schema()
    provider = cyber_ai.provider_status()
    registry_info = tool_registry()
    target_info = scope_summary()
    with store._db() as conn:
        counts = {}
        for table in ("cyber_tasks", "cyber_reports", "cyber_conversations", "cyber_executions"):
            row = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()
            counts[table.replace("cyber_", "")] = int(row["n"]) if row else 0
    return {
        "department": "OMONUX CYBER",
        "mode": "defensive-analysis",
        "provider": {
            "configured": provider["configured"],
            "active_provider_id": provider["active_provider_id"],
            "active": provider["active"],
            "environment_fallback_configured": provider["environment_fallback_configured"],
            "encryption_configured": provider["encryption_configured"],
        },
        "counts": counts,
        "tools": {
            "total": registry_info["total"],
            "available": registry_info["available"],
            "kali_bridge_online": registry_info["kali_bridge_online"],
            "categories": registry_info["categories"],
        },
        "targets": target_info,
        "labs": len(analysis.LAB_CATALOG),
        "playbooks": len(cyber_playbooks.PLAYBOOKS),
        "agents": len(cyber_playbooks.AGENTS),
        "findings": store.findings_summary(),
        "rulepacks": len(cyber_rulepacks.list_rulepacks().get("packs") or []),
        "capabilities": CAPABILITIES,
        "recent_tasks": [
            {k: task.get(k) for k in ("id", "title", "intent", "status", "severity", "created")}
            for task in store.list_tasks(5)
        ],
        "recent_reports": [
            {k: report.get(k) for k in ("id", "title", "kind", "severity", "created")}
            for report in store.list_reports(5)
        ],
        "safety": {
            "active_target_scanning_from_chat": False,
            "external_side_effects": False,
            "note": "Local defensive analysis and controlled lab guidance only. Authorized-target execution is not exposed through this workspace.",
        },
    }


# ---------------------------------------------------------------------------
# Task execution
# ---------------------------------------------------------------------------
def _chat_summary_from_task(task: dict[str, Any], report: dict[str, Any]) -> str:
    result = task.get("result") or {}
    findings = result.get("findings") or []
    ai_analysis = str(result.get("ai_analysis") or "").strip()
    lines: list[str] = []
    if ai_analysis:
        lines.append(ai_analysis)
        lines.append("")
    lines.append(f"**{task.get('title', 'Security task')}** — {task.get('summary', '')}")
    if findings:
        lines.append("")
        lines.append(f"Top findings ({len(findings)} total):")
        for finding in findings[:5]:
            lines.append(
                f"- **{str(finding.get('severity', 'info')).upper()}** · {finding.get('title', 'Finding')} "
                f"({finding.get('location', 'n/a')}) — {finding.get('remediation', '')}"
            )
        if len(findings) > 5:
            lines.append(f"- …and {len(findings) - 5} more in the saved report.")
    if report.get("id"):
        lines.append("")
        lines.append(f"Saved report: {report.get('title', 'Report')} (`{report.get('id')}`).")
    return "\n".join(lines).strip()


def _fallback_general_answer() -> str:
    return (
        "I'm OMONUX CYBER, the cybersecurity workspace inside AgentForge. I run local, defensive analysis "
        "and controlled lab guidance — I do not scan, probe or modify external systems from chat.\n\n"
        "You can give me:\n"
        + "\n".join(f"- {item}" for item in CAPABILITIES)
        + "\n\nPaste a code snippet, configuration excerpt, dependency manifest, or log excerpt and describe what you need. "
        "For example: \"Review this Python code for security issues\", \"Check my requirements.txt for supply-chain risks\", "
        "or \"Give me a beginner IDOR lab using OWASP Juice Shop\"."
    )


async def run_task(
    objective: str,
    *,
    conversation_id: str = "",
    intent: str | None = None,
    provider_id: str | None = None,
    memory: list[dict[str, Any]] | None = None,
    playbook_id: str | None = None,
) -> dict[str, Any]:
    objective = (objective or "").strip()
    if not objective:
        raise ValueError("Task objective is required.")
    if playbook_id:
        playbook = cyber_playbooks.get_playbook(playbook_id)
        if not playbook:
            raise ValueError("Playbook not found.")
        intent = playbook["intent"]
    else:
        if intent is None or intent not in analysis.INTENTS:
            intent, _ = analysis.classify_intent(objective)
        playbook = cyber_playbooks.playbook_for_intent(intent)
        intent = playbook["intent"]
    memory = memory or []
    provider = None
    provider_note = ""
    try:
        provider = cyber_ai.resolve_provider(provider_id, strict=bool(provider_id))
    except (KeyError, store.SecretStorageUnavailable) as exc:
        provider_note = str(exc)

    campaign = cyber_playbooks.execute_playbook(objective, playbook["id"], intent=intent)
    plan = dict(campaign["plan"])
    plan["intent"] = intent
    provider_used = "deterministic local engine"
    if provider and provider.configured and intent != "general_question":
        try:
            ai_plan = await cyber_ai.plan_with_model(provider, objective, intent, memory)
            if ai_plan:
                sanitized = cyber_ai.sanitize_plan(ai_plan)
                plan["model_guidance"] = sanitized
                plan["cautions"] = sanitized.get("cautions") or []
                plan["source"] = "model-assisted (advisory; deterministic playbook executes local checks)"
                plan["intent"] = intent
        except (cyber_ai.ProviderError, ValueError, TypeError) as exc:
            provider_note = f"Model planning unavailable: {exc}"
        except Exception:
            provider_note = "Model planning unavailable; deterministic plan used."

    task = store.create_task(
        conversation_id=conversation_id,
        title=str(plan.get("title") or "Security task"),
        intent=intent,
        objective=analysis.redact(objective, 4000),
        provider=provider_used,
    )
    store.update_task(task["id"], status="running", plan=plan)
    store.add_step(
        task["id"],
        0,
        "Select deterministic playbook and specialist agents",
        tool="playbook-selector",
        detail=f"playbook={playbook['id']} agents={','.join(plan.get('agents') or [])}",
    )

    started = time.monotonic()
    try:
        result = {
            "findings": campaign["findings"],
            "details": campaign["details"],
            "summary": campaign["summary"],
        }
        findings = result.get("findings") or []
        details = result.get("details") or {}
        deterministic_summary = str(result.get("summary") or "")
        store.add_agent_events(task["id"], campaign.get("agent_events") or [])
        for index, step in enumerate(plan.get("steps") or [], start=1):
            store.add_step(
                task["id"],
                index,
                str(step.get("title") or f"Step {index}"),
                tool=str(step.get("tool") or ""),
                status="completed",
                detail=str(step.get("detail") or ""),
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        engine_tools = {
            "static-code-review",
            "config-posture-review",
            "dependency-manifest-review",
            "incident-log-triage",
            "threat-intel-enrichment",
            "architecture-checklist",
            "monitoring-plan",
            "lab-guidance",
        }
        primary_tool = next(
            (tool for tool in (plan.get("tools") or []) if tool in engine_tools),
            (plan.get("tools") or ["local-analysis-engine"])[0],
        )
        store.add_execution(
            task_id=task["id"],
            tool=str(primary_tool),
            status="completed",
            input_preview=analysis.redact(objective, 300),
            output_preview=analysis.redact(deterministic_summary, 400),
            duration_ms=duration_ms,
        )

        ai_analysis = ""
        if provider and provider.configured:
            try:
                ai_analysis = await cyber_ai.synthesize(
                    provider,
                    request_text=objective,
                    intent=intent,
                    plan=plan,
                    findings=findings,
                    details=details,
                    summary=deterministic_summary,
                    memory=memory,
                )
                provider_used = provider.safe_name
            except cyber_ai.ProviderError as exc:
                provider_note = f"Model synthesis unavailable: {exc}"
            except Exception:
                provider_note = "Model synthesis unavailable; deterministic output used."

        severity = analysis.max_severity(findings)
        counts = analysis.severity_counts(findings)
        report_data = analysis.build_report(
            intent=intent,
            objective=objective,
            plan=plan,
            findings=findings,
            details=details,
            summary=deterministic_summary,
            provider=provider_used,
            generated_at=store.now(),
        )
        body = report_data["body"]
        if ai_analysis:
            body += "\n\n## Model-assisted analysis\n\n" + ai_analysis + "\n"
        if provider_note:
            body += "\n\n## Engine notes\n\n" + provider_note + "\n"
        report = store.create_report(
            task_id=task["id"],
            conversation_id=conversation_id,
            title=report_data["title"],
            kind=f"cyber-{intent}",
            severity=severity,
            summary=deterministic_summary,
            findings=findings,
            body=body,
        )
        store.register_report_findings(report["id"], task["id"], intent, findings)
        task_result = {
            "findings": findings,
            "details": details,
            "report_id": report["id"],
            "severity": severity,
            "counts": counts,
            "ai_analysis": ai_analysis,
            "provider_note": provider_note,
            "playbook_id": playbook["id"],
            "coverage": campaign.get("coverage") or {},
        }
        updated = store.update_task(
            task["id"],
            status="completed",
            result=task_result,
            summary=deterministic_summary,
            severity=severity,
            provider=provider_used,
        ) or task
        _audit(
            "cyber.task.completed",
            entity_type="task",
            entity_id=task["id"],
            detail=f"intent={intent} playbook={playbook['id']} severity={severity} findings={len(findings)} provider={provider_used}",
        )
        return {"task": updated, "report": report}
    except Exception as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        store.add_step(task["id"], 90, "Analysis failed", tool="cyber-engine", status="failed", detail=type(exc).__name__)
        store.add_execution(
            task_id=task["id"],
            tool="cyber-engine",
            status="failed",
            input_preview=analysis.redact(objective, 300),
            output_preview=analysis.redact(type(exc).__name__, 200),
            duration_ms=duration_ms,
        )
        failed = store.update_task(
            task["id"],
            status="failed",
            summary="The analysis engine could not complete this task. No external action was taken.",
            result={"error": type(exc).__name__},
            provider=provider_used,
        ) or task
        _audit("cyber.task.failed", entity_type="task", entity_id=task["id"], detail=type(exc).__name__, outcome="failed")
        report = store.create_report(
            task_id=task["id"],
            conversation_id=conversation_id,
            title=f"{plan.get('title', 'Security task')} — incomplete",
            kind=f"cyber-{intent}",
            severity="info",
            summary=failed.get("summary", ""),
            findings=[],
            body="# Analysis incomplete\n\nThe local analysis engine failed safely. No external action was taken.\n",
        )
        return {"task": failed, "report": report}


async def chat(
    message: str,
    *,
    conversation_id: str | None = None,
    provider_id: str | None = None,
    playbook_id: str | None = None,
) -> dict[str, Any]:
    message = (message or "").strip()
    if not message:
        raise ValueError("Message is required.")
    if len(message) > 20000:
        raise ValueError("Message is too long (maximum 20,000 characters).")
    if playbook_id and not cyber_playbooks.get_playbook(playbook_id):
        raise ValueError("Playbook not found.")
    store.ensure_schema()
    settings = store.get_settings()
    if conversation_id:
        conversation = store.get_conversation(conversation_id)
        if not conversation:
            raise KeyError("Conversation not found.")
    else:
        conversation = store.create_conversation(title=message[:80])
    memory_window = int(settings.get("memory_window") or 20)
    memory = store.recent_messages(conversation["id"], memory_window)
    store.add_message(conversation["id"], "user", message)
    if conversation.get("title") in ("New investigation", "New chat", ""):
        store.touch_conversation(conversation["id"], message[:80])

    intent, confidence = analysis.classify_intent(message)
    provider = None
    provider_note = ""
    try:
        provider = cyber_ai.resolve_provider(provider_id, strict=bool(provider_id))
    except KeyError:
        raise
    except store.SecretStorageUnavailable as exc:
        provider_note = str(exc)

    if intent != "general_question" or playbook_id:
        outcome = await run_task(
            message,
            conversation_id=conversation["id"],
            intent=intent,
            provider_id=provider_id,
            memory=memory,
            playbook_id=playbook_id,
        )
        task, report = outcome["task"], outcome["report"]
        response_text = _chat_summary_from_task(task, report)
        if provider_note:
            response_text += f"\n\nProvider note: {provider_note}"
        meta = {
            "intent": task.get("intent", intent),
            "task_id": task["id"],
            "report_id": report["id"],
            "severity": task.get("severity", "info"),
            "playbook_id": (task.get("result") or {}).get("playbook_id", ""),
        }
        store.add_message(conversation["id"], "assistant", response_text, meta)
        store.add_memory(conversation["id"], f"{task.get('intent')}: {message[:160]}", kind="task")
        return {
            "conversation_id": conversation["id"],
            "message": response_text,
            "intent": task.get("intent", intent),
            "confidence": confidence,
            "task_id": task["id"],
            "report_id": report["id"],
            "provider_used": task.get("provider", ""),
            "severity": task.get("severity", "info"),
        }

    response_text = ""
    provider_used = "deterministic local engine"
    if provider and provider.configured:
        try:
            response_text = await cyber_ai.general_answer(provider, message, memory)
            provider_used = provider.safe_name
        except cyber_ai.ProviderError as exc:
            provider_note = str(exc)
    if not response_text:
        response_text = _fallback_general_answer()
        if provider_note:
            response_text += f"\n\n_Note: {provider_note}_"
    meta = {"intent": intent}
    store.add_message(conversation["id"], "assistant", response_text, meta)
    return {
        "conversation_id": conversation["id"],
        "message": response_text,
        "intent": intent,
        "confidence": confidence,
        "task_id": None,
        "report_id": None,
        "provider_used": provider_used,
        "severity": "info",
    }


def conversation_detail(ident: str) -> dict[str, Any]:
    conversation = store.get_conversation(ident)
    if not conversation:
        raise KeyError("Conversation not found.")
    return {
        "conversation": conversation,
        "messages": store.list_messages(ident),
        "tasks": store.list_tasks(50, ident),
        "reports": [
            {k: report.get(k) for k in ("id", "task_id", "title", "kind", "severity", "summary", "created")}
            for report in store.list_reports(50, ident)
        ],
    }
