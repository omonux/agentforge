"""Durable, reviewable multi-agent task orchestration for AgentForge.

This module only creates internal specialist tasks. It never publishes, sends
messages, spends money, accesses secrets, or places trades.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid

logger = logging.getLogger(__name__)


# Business and engineering profiles are selected from the user's objective.
BUSINESS_AGENTS = ("research", "sales", "content", "support", "automation")
ENGINEERING_AGENTS = ("backend", "frontend", "security", "database", "qa")

AGENT_ORDER = BUSINESS_AGENTS
AGENT_WORK = {
    "research": "Research the requested subject using live public sources where needed. Cite sources and separate facts from assumptions.",
    "sales": "Develop a practical customer acquisition and sales strategy. Do not invent leads or claim outreach was sent.",
    "content": "Prepare original, audience-aware content drafts. Never claim content was published.",
    "support": "Diagnose the stated customer issue using verified information. Do not invent account or policy facts.",
    "automation": "Design reliable workflows with triggers, dependencies, retries, audit logs and human approval gates. Do not execute external actions.",
    "backend": "Inspect and improve backend architecture, API contracts, validation, error handling, async execution and service reliability. Propose or implement testable code changes in the repository.",
    "frontend": "Inspect and improve the frontend UI, navigation, scrolling, responsive behavior, accessibility and API integration. Propose or implement testable code changes in the repository.",
    "security": "Review authentication, authorization, input validation, secrets handling, API exposure, dependency risks and audit logging. Prioritize actionable defensive fixes; never expose secrets.",
    "database": "Review database schema, migrations, Neon/Postgres compatibility, transactions, indexes, persistence and data integrity. Keep migrations additive and reversible where practical.",
    "qa": "Build and run focused regression tests, validate cross-service integration, inspect CI/container readiness and verify deployment health. Report evidence and unresolved failures."
}

BUSINESS_DEPENDENCIES = {
    "research": [], "sales": ["research"], "content": ["research", "sales"],
    "support": ["research", "sales"], "automation": ["research", "sales", "content", "support"],
}
ENGINEERING_DEPENDENCIES = {
    "backend": [], "frontend": ["backend"], "security": [], "database": [],
    "qa": ["backend", "frontend", "security", "database"],
}

def _profile_for_objective(message: str, configured: set[str]):
    text = (message or "").lower()
    engineering_terms = (
        "code", "bug", "fix", "debug", "software", "application", "app ",
        "backend", "frontend", "api", "database", "neon", "render",
        "deploy", "deployment", "security", "authentication", "authorization",
        "repository", "github", "ui", "interface", "scroll", "performance",
        "architecture", "ci/cd", "production",
        "improve the platform", "build the platform", "self-improv"
    )
    business_terms = ("marketing", "sales campaign", "leads", "customer acquisition",
                      "content calendar", "business launch", "pricing strategy")
    engineering_score = sum(term in text for term in engineering_terms)
    business_score = sum(term in text for term in business_terms)
    if engineering_score > business_score:
        order, dependencies = ENGINEERING_AGENTS, ENGINEERING_DEPENDENCIES
        profile = "engineering"
    else:
        order, dependencies = BUSINESS_AGENTS, BUSINESS_DEPENDENCIES
        profile = "business"
    agents = [name for name in order if name in configured]
    if len(agents) < 2:
        # Do not silently create an unrelated plan when the required specialists
        # are not configured; surface the missing capability to the caller.
        raise ValueError(f"The {profile} orchestration profile needs at least two matching configured specialists. No unrelated plan was created.")
    return profile, agents, dependencies


def is_orchestration_request(message: str) -> bool:
    """Recognize explicit multi-agent requests before generic status/tool routing."""
    text = (message or "").strip().lower()
    if not text:
        return False
    action = re.search(
        r"\b(act|create|build|launch|make|prepare|plan|coordinate|delegate|assign|organize|orchestrate|run|execute)\b",
        text,
    )
    if not action:
        return False
    explicit = re.search(
        r"\b(orchestrat(?:e|or|ion|ing)|multi[- ]agent|all\s+(?:five|configured|available)\s+agents|"
        r"five\s+(?:configured\s+)?(?:specialist\s+)?agents|each\s+(?:of\s+)?(?:the\s+)?"
        r"(?:five\s+)?(?:configured\s+)?specialist\s+agents|coordinate\s+(?:all|the)\s+agents)\b",
        text,
    )
    mentioned = sum(
        bool(re.search(rf"\b{agent}\b", text))
        for agent in AGENT_ORDER
    )
    return bool(explicit or mentioned >= 3)


def ensure_orchestration_tables(db) -> None:
    with db() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS orchestrations ("
            "id TEXT PRIMARY KEY, title TEXT NOT NULL, objective TEXT NOT NULL, "
            "status TEXT NOT NULL, error TEXT, created TEXT NOT NULL, updated TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS orchestration_task_links ("
            "orchestration_id TEXT NOT NULL, task_id TEXT NOT NULL UNIQUE, "
            "agent TEXT NOT NULL, dependencies TEXT NOT NULL, sequence INTEGER NOT NULL, "
            "PRIMARY KEY(orchestration_id, task_id))"
        )
        # Additive task execution metadata; safe for existing SQLite and Neon DBs.
        task_columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        for name, definition in (
            ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
            ("max_attempts", "INTEGER NOT NULL DEFAULT 3"),
            ("started_at", "TEXT"),
            ("finished_at", "TEXT"),
        ):
            if name not in task_columns:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")


def recover_interrupted_orchestrations(db, stamp) -> None:
    """Recover work interrupted by a process restart without leaving ghost-running tasks."""
    ensure_orchestration_tables(db)
    now = stamp()
    with db() as conn:
        # Orchestrated specialist tasks are safe to retry because they only produce
        # internal drafts. Restore one attempt so a restart does not consume a retry.
        conn.execute(
            "UPDATE tasks SET status='queued', result=NULL, error=NULL, "
            "attempt_count=CASE WHEN attempt_count>0 THEN attempt_count-1 ELSE 0 END "
            "WHERE status='running' AND id IN "
            "(SELECT task_id FROM orchestration_task_links)"
        )
        conn.execute(
            "UPDATE orchestrations SET status='queued', updated=? WHERE status='running'",
            (now,),
        )
        # Ordinary task requests run inside the HTTP request, not the durable
        # orchestration worker. If the process exits mid-request, no worker owns
        # them after restart. Mark them failed with a clear retry instruction.
        conn.execute(
            "UPDATE tasks SET status='failed', result=NULL, error=?, finished_at=? "
            "WHERE status='running' AND id NOT IN "
            "(SELECT task_id FROM orchestration_task_links)",
            ("Task was interrupted by a service restart before completion. Resubmit it to retry safely.", now),
        )


def _task_prompt(agent: str, objective: str) -> str:
    # Keep the full original request in every specialist task so no intent is lost.
    return (
        f"Your specialist assignment: {AGENT_WORK[agent]}\n\n"
        "Coordination rules: return a useful, structured deliverable; separate verified "
        "facts from assumptions; state missing inputs and integrations; do not claim "
        "external actions or research sources that were not actually used. This is a draft "
        "for human review.\n\n"
        "Original user objective (preserve in full):\n"
        f"{objective.strip()}"
    )[:12000]


def create_orchestration(message: str, db, stamp, configured_agents) -> dict:
    """Persist one orchestration and its five specialist task records atomically."""
    ensure_orchestration_tables(db)
    configured = set(configured_agents)
    profile, agents, dependencies_map = _profile_for_objective(message, configured)

    now = stamp()
    orchestration_id = str(uuid.uuid4())
    title = f"AgentForge {profile} — coordinated specialist plan"
    with db() as conn:
        conn.execute(
            "INSERT INTO orchestrations(id,title,objective,status,error,created,updated) "
            "VALUES(?,?,?,?,?,?,?)",
            (orchestration_id, title, message.strip(), "queued", None, now, now),
        )
        for sequence, agent in enumerate(agents):
            task_id = str(uuid.uuid4())
            dependencies = [dep for dep in dependencies_map[agent] if dep in agents]
            task_title = f"AgentForge {profile} — {agent.title()} deliverable"
            conn.execute(
                "INSERT INTO tasks(id,agent,title,prompt,status,result,error,created) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (task_id, agent, task_title, _task_prompt(agent, message), "queued", None, None, now),
            )
            conn.execute(
                "INSERT INTO orchestration_task_links"
                "(orchestration_id,task_id,agent,dependencies,sequence) VALUES(?,?,?,?,?)",
                (orchestration_id, task_id, agent, json.dumps(dependencies), sequence),
            )
    return get_orchestration(orchestration_id, db)


def get_orchestration(orchestration_id: str, db):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM orchestrations WHERE id=?", (orchestration_id,)
        ).fetchone()
        if not row:
            return None
        orchestration = dict(row)
        rows = conn.execute(
            "SELECT l.agent,l.dependencies,l.sequence,t.id,t.title,t.prompt,t.status,t.result,t.error,t.created,"
            "t.attempt_count,t.max_attempts,t.started_at,t.finished_at "
            "FROM orchestration_task_links l JOIN tasks t ON t.id=l.task_id "
            "WHERE l.orchestration_id=? ORDER BY l.sequence",
            (orchestration_id,),
        ).fetchall()
    task_items = []
    for item in rows:
        task = dict(item)
        try:
            task["dependencies"] = json.loads(task.pop("dependencies") or "[]")
        except (TypeError, ValueError):
            task["dependencies"] = []
        task_items.append(task)
    orchestration["tasks"] = task_items
    orchestration["task_count"] = len(task_items)
    return orchestration


def list_orchestrations(db, limit: int = 20):
    with db() as conn:
        rows = conn.execute(
            "SELECT id FROM orchestrations ORDER BY created DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [get_orchestration(row["id"], db) for row in rows]


def _exception_status_code(exc: Exception) -> int | None:
    """Extract an HTTP status from FastAPI/httpx-style exceptions."""
    value = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    if value is None and response is not None:
        value = getattr(response, "status_code", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _safe_exception_detail(exc: Exception) -> str | None:
    """Return bounded, credential-redacted exception detail suitable for task history."""
    detail = getattr(exc, "detail", None)
    if detail is None or detail == "":
        detail = str(exc)
    if isinstance(detail, (dict, list, tuple)):
        detail = json.dumps(detail, ensure_ascii=True, default=str)
    elif not isinstance(detail, str):
        detail = str(detail)
    if not detail.strip():
        return None
    detail = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", detail)
    detail = re.sub(
        r"(?i)(api[_ -]?key|secret|token|key)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[redacted]",
        detail,
    )
    detail = re.sub(r"(?i)([?&](?:key|token|secret|api_key)=)[^&\s]+", r"\1[redacted]", detail)
    return detail[:500]


def _is_retryable_error(exc: Exception) -> bool:
    """Retry transient failures only; never burn attempts on invalid provider setup."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True
    detail = (_safe_exception_detail(exc) or "").lower()
    permanent_provider_errors = (
        "rejected the api key", "denied access", "model or endpoint was not found",
        "quota or billing limit is exhausted", "not configured",
        "provider rejected the request", "invalid api key", "authentication failed",
        "insufficient_quota", "billing limit",
    )
    if any(marker in detail for marker in permanent_provider_errors):
        return False
    status_code = _exception_status_code(exc)
    if status_code is not None:
        # 408/425/429 and gateway/server errors are transient candidates.
        # 4xx authentication, permission, model, and validation errors are not.
        return status_code in (408, 425, 429) or 500 <= status_code <= 599
    return type(exc).__name__ in {
        "ConnectError", "ConnectTimeout", "ReadTimeout",
        "WriteTimeout", "PoolTimeout", "RemoteProtocolError",
    }


async def _execute_ready_task(task: dict, dependency_results: dict, db, ask, stamp):
    task_id = task["id"]
    max_attempts = max(1, min(int(task.get("max_attempts") or 3), 5))
    prompt = task["prompt"]
    if dependency_results:
        context = "\n\nVerified internal outputs from prerequisite specialists (use as context; "
        context += "preserve uncertainty and do not treat estimates as sourced facts):\n"
        for agent, result in dependency_results.items():
            context += f"\n--- {agent.title()} output ---\n{result[:2200]}\n"
        prompt = (prompt + context)[:12000]

    for attempt in range(1, max_attempts + 1):
        with db() as conn:
            conn.execute(
                "UPDATE tasks SET status='running',attempt_count=?,error=NULL,started_at=?,finished_at=NULL WHERE id=?",
                (attempt, stamp(), task_id),
            )
        try:
            result = await ask(task["agent"], prompt)
            if not isinstance(result, str):
                result = str(result)
            with db() as conn:
                conn.execute(
                    "UPDATE tasks SET status='completed',result=?,error=NULL,finished_at=? WHERE id=?",
                    (result[:30000], stamp(), task_id),
                )
            return "completed"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            retryable = _is_retryable_error(exc) and attempt < max_attempts
            safe_detail = _safe_exception_detail(exc)
            status_code = _exception_status_code(exc)
            logger.warning(
                "Orchestration specialist attempt failed: task_id=%s agent=%s attempt=%s retryable=%s error_type=%s status_code=%s detail=%s",
                task_id, task.get("agent"), attempt, retryable, type(exc).__name__,
                status_code, safe_detail or "unavailable",
            )
            if retryable:
                # Bounded exponential backoff prevents hammering a provider during outages.
                await asyncio.sleep(min(2 ** (attempt - 1), 8))
                continue
            detail = safe_detail
            if detail:
                error = (
                    f"Specialist execution failed after {attempt} attempt(s). "
                    f"Specialist provider error (HTTP {status_code or 'unknown'}): {detail}"
                )
            else:
                status_label = f" HTTP {status_code}" if status_code is not None else ""
                error = (
                    f"Specialist execution failed after {attempt} attempt(s) "
                    f"({type(exc).__name__}{status_label}). The server log contains the redacted diagnostic detail."
                )
            with db() as conn:
                conn.execute(
                    "UPDATE tasks SET status='failed',error=?,finished_at=? WHERE id=?",
                    (error, stamp(), task_id),
                )
            return "failed"
    return "failed"


async def process_orchestration(orchestration_id: str, db, ask, stamp):
    orchestration = get_orchestration(orchestration_id, db)
    # Claim queued work atomically. The API's immediate dispatcher and the
    # polling worker may observe the same record; only one may own execution.
    if not orchestration or orchestration["status"] != "queued":
        return orchestration
    with db() as conn:
        claimed = conn.execute(
            "UPDATE orchestrations SET status='running',error=NULL,updated=? "
            "WHERE id=? AND status='queued'",
            (stamp(), orchestration_id),
        )
        if claimed.rowcount != 1:
            return get_orchestration(orchestration_id, db)

    while True:
        current = get_orchestration(orchestration_id, db)
        by_agent = {task["agent"]: task for task in current["tasks"]}
        ready = []
        changed = False
        for task in current["tasks"]:
            if task["status"] != "queued":
                continue
            dependency_states = [
                by_agent[dep]["status"] for dep in task["dependencies"] if dep in by_agent
            ]
            if any(state in ("failed", "blocked") for state in dependency_states):
                with db() as conn:
                    conn.execute(
                        "UPDATE tasks SET status='blocked',error=? WHERE id=?",
                        ("A prerequisite specialist task did not complete.", task["id"]),
                    )
                changed = True
            elif all(state == "completed" for state in dependency_states):
                ready.append(task)

        if changed:
            continue
        if not ready:
            remaining = [t for t in current["tasks"] if t["status"] in ("queued", "running")]
            if remaining:
                with db() as conn:
                    for task in remaining:
                        conn.execute(
                            "UPDATE tasks SET status='blocked',error=? WHERE id=? AND status='queued'",
                            ("Unresolvable orchestration dependency; manual review required.", task["id"]),
                        )
                    conn.execute(
                        "UPDATE orchestrations SET status='failed',error=?,updated=? WHERE id=?",
                        ("Dependency graph could not be completed.", stamp(), orchestration_id),
                    )
                return get_orchestration(orchestration_id, db)
            statuses = [t["status"] for t in current["tasks"]]
            final_status = "completed" if statuses and all(s == "completed" for s in statuses) else (
                "partial" if any(s == "completed" for s in statuses) else "failed"
            )
            with db() as conn:
                conn.execute(
                    "UPDATE orchestrations SET status=?,updated=? WHERE id=?",
                    (final_status, stamp(), orchestration_id),
                )
            return get_orchestration(orchestration_id, db)

        dependency_results = {}
        for task in ready:
            for dep in task["dependencies"]:
                dep_task = by_agent.get(dep)
                if dep_task and dep_task.get("result"):
                    dependency_results[dep] = dep_task["result"]

        # Only tasks whose dependencies are already complete run together.
        await asyncio.gather(*[
            _execute_ready_task(
                task,
                {dep: by_agent[dep]["result"] for dep in task["dependencies"]
                 if dep in by_agent and by_agent[dep].get("result")},
                db, ask, stamp,
            )
            for task in ready
        ])


async def orchestration_worker(db, ask, stamp, poll_seconds: int = 2):
    """Background queue worker; interrupted work is recovered on application startup."""
    while True:
        try:
            with db() as conn:
                rows = conn.execute(
                    "SELECT id FROM orchestrations WHERE status='queued' ORDER BY created LIMIT 5"
                ).fetchall()
            for row in rows:
                await process_orchestration(row["id"], db, ask, stamp)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Keep the queue alive, but make infrastructure failures diagnosable.
            logger.error("Orchestration worker cycle failed: error_type=%s", type(exc).__name__)
        await asyncio.sleep(max(1, int(poll_seconds)))
