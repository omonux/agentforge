"""OMONUX CYBER API surface (/api/v1/cyber).

Protected by the existing private-owner session + CSRF middleware. All routes
sit behind the workspace authentication gate; nothing is added to the public
allowlist.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import cyber_ai, cyber_analysis, cyber_playbooks, cyber_service as service, cyber_store as store

router = APIRouter(prefix="/api/v1/cyber", tags=["OMONUX CYBER"])


class ChatInput(BaseModel):
    message: str = Field(min_length=1, max_length=20000)
    conversation_id: str | None = Field(default=None, max_length=64)
    provider_id: str | None = Field(default=None, max_length=64)
    playbook_id: str | None = Field(default=None, max_length=80)


class ConversationInput(BaseModel):
    title: str = Field(default="New investigation", max_length=120)


class TaskInput(BaseModel):
    objective: str = Field(min_length=1, max_length=20000)
    intent: str | None = Field(default=None, max_length=40)
    provider_id: str | None = Field(default=None, max_length=64)
    playbook_id: str | None = Field(default=None, max_length=80)


class ProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=8, max_length=500)
    model: str = Field(min_length=1, max_length=160)
    api_key: str = Field(default="", max_length=4096)
    timeout_seconds: int = Field(default=45, ge=5, le=300)
    max_retries: int = Field(default=2, ge=1, le=5)
    activate: bool = False


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = Field(default=None, min_length=8, max_length=500)
    model: str | None = Field(default=None, min_length=1, max_length=160)
    api_key: str | None = Field(default=None, max_length=4096)
    timeout_seconds: int | None = Field(default=None, ge=5, le=300)
    max_retries: int | None = Field(default=None, ge=1, le=5)


class SettingsInput(BaseModel):
    active_provider_id: str | None = Field(default=None, max_length=64)
    memory_window: int | None = Field(default=None, ge=4, le=60)
    temperature: float | None = Field(default=None, ge=0, le=1)


class TargetCreate(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    target: str = Field(min_length=1, max_length=500)
    target_type: Literal["domain", "host", "url", "cidr", "repository"]
    scope_notes: str = Field(default="", max_length=2000)
    rate_limit_per_minute: int = Field(default=60, ge=1, le=600)
    max_concurrency: int = Field(default=4, ge=1, le=32)
    allow_active_scan: bool = True


class TargetAuthorize(BaseModel):
    evidence: str = Field(min_length=1, max_length=2000)
    expires: str = Field(default="", max_length=64)


class TargetRevoke(BaseModel):
    reason: str = Field(default="", max_length=400)


class FindingTriageInput(BaseModel):
    status: Literal["new", "triaged", "accepted", "false_positive", "risk_accepted", "fixed"]
    note: str | None = Field(default=None, max_length=2000)


def _handle(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        message = str(exc).strip("'\"") or "Resource not found."
        return HTTPException(404, message)
    if isinstance(exc, store.SecretStorageUnavailable):
        return HTTPException(503, str(exc))
    if isinstance(exc, cyber_ai.ProviderError):
        return HTTPException(502, str(exc))
    return HTTPException(400, str(exc))


# ---------------------------------------------------------------------------
# Status, tools, labs
# ---------------------------------------------------------------------------
@router.get("/status")
def cyber_status():
    return service.status()


@router.get("/tools")
def cyber_tools():
    return service.tool_registry()


@router.get("/labs")
def cyber_labs():
    return service.lab_catalog()


@router.get("/playbooks")
def cyber_playbooks_catalog():
    return service.playbook_catalog()


@router.get("/rulepacks")
def cyber_rulepacks_catalog():
    return service.rulepack_catalog()


@router.get("/interop")
def cyber_interop_status():
    return service.interop_status()


# ---------------------------------------------------------------------------
# Providers and settings
# ---------------------------------------------------------------------------
@router.get("/providers")
def list_providers():
    return cyber_ai.provider_status()


@router.post("/providers")
def create_provider(item: ProviderCreate):
    try:
        base_url = cyber_ai.validate_base_url(item.base_url)
        created = store.create_provider(
            name=item.name,
            base_url=base_url,
            model=item.model,
            api_key=item.api_key,
            timeout_seconds=item.timeout_seconds,
            max_retries=item.max_retries,
            activate=item.activate,
        )
    except (ValueError, store.SecretStorageUnavailable) as exc:
        raise _handle(exc)
    return {"provider": created, "key_returned": False}


@router.patch("/providers/{ident}")
def update_provider(ident: str, item: ProviderUpdate):
    try:
        if store.get_provider(ident) is None:
            raise KeyError("Provider not found.")
        fields = item.model_dump(exclude_unset=True)
        if fields.get("base_url"):
            fields["base_url"] = cyber_ai.validate_base_url(fields["base_url"])
        updated = store.update_provider(ident, **fields)
    except (ValueError, KeyError, store.SecretStorageUnavailable) as exc:
        raise _handle(exc)
    return {"provider": updated, "key_returned": False}


@router.delete("/providers/{ident}")
def delete_provider(ident: str):
    if not store.delete_provider(ident):
        raise HTTPException(404, "Provider not found.")
    return {"deleted": True, "id": ident}


@router.post("/providers/{ident}/activate")
def activate_provider(ident: str):
    provider = store.activate_provider(ident)
    if not provider:
        raise HTTPException(404, "Provider not found.")
    return {"active_provider_id": ident, "provider": provider, "key_returned": False}


@router.post("/providers/{ident}/test")
async def test_provider(ident: str):
    try:
        provider = cyber_ai.resolve_provider(ident, strict=True)
        if not provider:
            raise HTTPException(404, "Provider not found.")
        return await cyber_ai.probe(provider)
    except HTTPException:
        raise
    except (KeyError, cyber_ai.ProviderError, store.SecretStorageUnavailable) as exc:
        raise _handle(exc)


@router.get("/settings")
def get_settings():
    settings = store.get_settings()
    return {
        "settings": settings,
        "provider_status": cyber_ai.provider_status(),
        "encryption_configured": bool(__import__("os").getenv("SECRET_ENCRYPTION_KEY", "").strip()),
    }


@router.put("/settings")
def put_settings(item: SettingsInput):
    try:
        if item.active_provider_id:
            if item.active_provider_id == "env":
                if not cyber_ai._env_provider():
                    raise ValueError("The environment provider is not configured.")
            elif store.get_provider(item.active_provider_id) is None:
                raise ValueError("Selected provider was not found.")
        updated = store.update_settings(
            active_provider_id=item.active_provider_id,
            memory_window=item.memory_window,
            temperature=item.temperature,
        )
    except (ValueError, KeyError, store.SecretStorageUnavailable) as exc:
        raise _handle(exc)
    return {"settings": updated}


# ---------------------------------------------------------------------------
# Conversations and chat
# ---------------------------------------------------------------------------
@router.get("/conversations")
def list_conversations(limit: int = Query(default=50, ge=1, le=200)):
    return {"conversations": store.list_conversations(limit)}


@router.post("/conversations")
def create_conversation(item: ConversationInput):
    return {"conversation": store.create_conversation(item.title)}


@router.get("/conversations/{ident}")
def get_conversation(ident: str):
    try:
        return service.conversation_detail(ident)
    except KeyError as exc:
        raise _handle(exc)


@router.delete("/conversations/{ident}")
def delete_conversation(ident: str):
    if not store.delete_conversation(ident):
        raise HTTPException(404, "Conversation not found.")
    return {"deleted": True, "id": ident}


@router.post("/chat")
async def cyber_chat(item: ChatInput):
    try:
        return await service.chat(
            item.message,
            conversation_id=item.conversation_id,
            provider_id=item.provider_id,
            playbook_id=item.playbook_id,
        )
    except (ValueError, KeyError, store.SecretStorageUnavailable, cyber_ai.ProviderError) as exc:
        raise _handle(exc)


# ---------------------------------------------------------------------------
# Tasks, reports, executions
# ---------------------------------------------------------------------------
@router.get("/tasks")
def list_tasks(
    limit: int = Query(default=50, ge=1, le=200),
    conversation_id: str = Query(default="", max_length=64),
):
    return {"tasks": store.list_tasks(limit, conversation_id)}


@router.get("/tasks/{ident}")
def get_task(ident: str):
    task = store.get_task(ident)
    if not task:
        raise HTTPException(404, "Task not found.")
    report = next((r for r in store.list_reports(200) if r.get("task_id") == ident), None)
    return {
        "task": task,
        "steps": store.list_steps(ident),
        "agent_events": store.list_agent_events(ident),
        "report": report,
    }


@router.post("/tasks")
async def run_task(item: TaskInput):
    intent = item.intent
    if intent and not item.playbook_id and intent not in cyber_analysis.INTENTS:
        raise HTTPException(400, "Unsupported intent.")
    if item.playbook_id and not cyber_playbooks.get_playbook(item.playbook_id):
        raise HTTPException(404, "Playbook not found.")
    try:
        return await service.run_task(
            item.objective,
            intent=intent,
            provider_id=item.provider_id,
            playbook_id=item.playbook_id,
        )
    except (ValueError, KeyError, store.SecretStorageUnavailable, cyber_ai.ProviderError) as exc:
        raise _handle(exc)


@router.get("/reports")
def list_reports(
    limit: int = Query(default=50, ge=1, le=200),
    conversation_id: str = Query(default="", max_length=64),
):
    return {"reports": store.list_reports(limit, conversation_id)}


@router.get("/reports/{ident}")
def get_report(ident: str):
    report = store.get_report(ident)
    if not report:
        raise HTTPException(404, "Report not found.")
    return {"report": report}


@router.get("/reports/{ident}/export")
def export_report(ident: str, format: Literal["markdown", "json", "sarif", "skill"] = Query(default="markdown")):
    try:
        return service.export_report(ident, format)
    except KeyError as exc:
        raise _handle(exc)


# ---------------------------------------------------------------------------
# Finding lifecycle and triage
# ---------------------------------------------------------------------------
@router.get("/findings")
def list_findings(
    limit: int = Query(default=100, ge=1, le=500),
    status: Literal["new", "triaged", "accepted", "false_positive", "risk_accepted", "fixed"] | None = Query(default=None),
    severity: Literal["critical", "high", "medium", "low", "info"] | None = Query(default=None),
    search: str = Query(default="", max_length=120),
):
    return service.findings_overview(
        limit=limit,
        status=status or "",
        severity=severity or "",
        search=search,
    )


@router.get("/findings/{ident}")
def get_finding(ident: str):
    finding = store.get_finding(ident)
    if not finding:
        raise HTTPException(404, "Finding not found.")
    return {"finding": finding}


@router.patch("/findings/{ident}")
def triage_finding(ident: str, item: FindingTriageInput):
    try:
        updated = service.triage_finding(ident, status=item.status, note=item.note)
    except (KeyError, ValueError) as exc:
        raise _handle(exc)
    return {"finding": updated}


@router.get("/executions")
def list_executions(limit: int = Query(default=100, ge=1, le=300)):
    return {"executions": store.list_executions(limit)}


# ---------------------------------------------------------------------------
# Authorized targets (reuses the existing CyberLab authorization gate)
# ---------------------------------------------------------------------------
@router.get("/targets")
def list_targets():
    return {"targets": service.list_targets(), "scope": service.scope_summary()}


@router.post("/targets")
def register_target(item: TargetCreate):
    try:
        created = service.create_target(
            label=item.label,
            target=item.target,
            target_type=item.target_type,
            scope_notes=item.scope_notes,
            rate_limit_per_minute=item.rate_limit_per_minute,
            max_concurrency=item.max_concurrency,
            allow_active_scan=item.allow_active_scan,
        )
    except (ValueError, KeyError) as exc:
        raise _handle(exc)
    return {"target": created, "note": "New targets start unverified. Authorization evidence is required before any active use."}


@router.post("/targets/{ident}/authorize")
def authorize_target(ident: str, item: TargetAuthorize):
    try:
        updated = service.authorize_target(ident, evidence=item.evidence, expires=item.expires)
    except (ValueError, KeyError) as exc:
        raise _handle(exc)
    return {"target": updated}


@router.post("/targets/{ident}/revoke")
def revoke_target(ident: str, item: TargetRevoke):
    try:
        updated = service.revoke_target(ident, reason=item.reason)
    except (ValueError, KeyError) as exc:
        raise _handle(exc)
    return {"target": updated}


@router.delete("/targets/{ident}")
def delete_target(ident: str):
    try:
        service.delete_target(ident)
    except (ValueError, KeyError) as exc:
        raise _handle(exc)
    return {"deleted": True, "id": ident}
