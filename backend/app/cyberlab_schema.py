"""OMONUX CyberLab persistence layer.

Every table is created additively with ``CREATE TABLE IF NOT EXISTS`` so the
existing AgentForge Neon database is never altered or dropped. CyberLab owns a
single ``cyberlab_`` table prefix and shares the workspace connection adapter in
``app.database`` (SQLite in development, Neon PostgreSQL in production).

The schema covers: security projects, authorized targets, agent configurations,
the tool registry, assessment jobs, scan runs, vulnerability findings, evidence,
reports, audit logs, permissions, the Kali execution bridge and the facial
authentication research laboratory.
"""
from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .database import connect

DB = Path(os.getenv("DATABASE_PATH", "./agentforge.db"))

SCHEMA_VERSION = "cyberlab-1"

# ---------------------------------------------------------------------------
# Schema definition
# ---------------------------------------------------------------------------
# Statements are written in the portable subset supported by app.database._translate_sql
# (``?`` placeholders, ``CREATE TABLE IF NOT EXISTS``, no SQLite-only types).
TABLES: tuple[str, ...] = (
    # Security projects group targets, jobs and findings under one engagement.
    """CREATE TABLE IF NOT EXISTS cyberlab_projects(
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        owner TEXT NOT NULL DEFAULT 'omonux',
        status TEXT NOT NULL DEFAULT 'active',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Authorized targets. A target must be authorized before any active probe.
    """CREATE TABLE IF NOT EXISTS cyberlab_targets(
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        label TEXT NOT NULL,
        target TEXT NOT NULL,
        target_type TEXT NOT NULL,
        authorization TEXT NOT NULL DEFAULT 'unverified',
        authorization_evidence TEXT NOT NULL DEFAULT '',
        authorized_by TEXT NOT NULL DEFAULT '',
        authorization_expires TEXT NOT NULL DEFAULT '',
        scope_notes TEXT NOT NULL DEFAULT '',
        rate_limit_per_minute INTEGER NOT NULL DEFAULT 60,
        max_concurrency INTEGER NOT NULL DEFAULT 4,
        allow_active_scan INTEGER NOT NULL DEFAULT 1,
        allow_exploitation INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Agent configuration: enablement, autonomy level and per-agent limits.
    """CREATE TABLE IF NOT EXISTS cyberlab_agents(
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        purpose TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,
        autonomy TEXT NOT NULL DEFAULT 'supervised',
        requires_approval INTEGER NOT NULL DEFAULT 0,
        max_steps INTEGER NOT NULL DEFAULT 12,
        timeout_seconds INTEGER NOT NULL DEFAULT 300,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Tool registry: deterministic capability metadata for every security tool.
    """CREATE TABLE IF NOT EXISTS cyberlab_tools(
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        category TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        executor TEXT NOT NULL DEFAULT 'internal',
        command_template TEXT NOT NULL DEFAULT '',
        requires_target INTEGER NOT NULL DEFAULT 1,
        requires_authorization INTEGER NOT NULL DEFAULT 0,
        active_probe INTEGER NOT NULL DEFAULT 0,
        destructive INTEGER NOT NULL DEFAULT 0,
        needs_kali INTEGER NOT NULL DEFAULT 0,
        default_timeout_seconds INTEGER NOT NULL DEFAULT 120,
        max_timeout_seconds INTEGER NOT NULL DEFAULT 900,
        owasp_controls TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Assessment jobs: the shared task system agents exchange structured work through.
    """CREATE TABLE IF NOT EXISTS cyberlab_jobs(
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        target_id TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        objective TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'queued',
        priority INTEGER NOT NULL DEFAULT 5,
        requested_by TEXT NOT NULL DEFAULT 'owner',
        plan TEXT NOT NULL DEFAULT '[]',
        result TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        started_at TEXT NOT NULL DEFAULT '',
        finished_at TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Individual agent steps inside a job (shared structured result exchange).
    """CREATE TABLE IF NOT EXISTS cyberlab_job_steps(
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        agent_slug TEXT NOT NULL,
        seq INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'queued',
        input TEXT NOT NULL DEFAULT '{}',
        output TEXT NOT NULL DEFAULT '{}',
        error TEXT NOT NULL DEFAULT '',
        started_at TEXT NOT NULL DEFAULT '',
        finished_at TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
    # Scan runs: one execution of one tool against one target.
    """CREATE TABLE IF NOT EXISTS cyberlab_scans(
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL DEFAULT '',
        project_id TEXT NOT NULL,
        target_id TEXT NOT NULL,
        tool_slug TEXT NOT NULL,
        agent_slug TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'queued',
        mode TEXT NOT NULL DEFAULT 'real',
        command TEXT NOT NULL DEFAULT '',
        executor TEXT NOT NULL DEFAULT '',
        exit_code INTEGER,
        duration_ms INTEGER NOT NULL DEFAULT 0,
        output TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        evidence_count INTEGER NOT NULL DEFAULT 0,
        finding_count INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL DEFAULT '',
        finished_at TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
    # Vulnerability findings. Every finding carries the Phase 6 evidence contract.
    """CREATE TABLE IF NOT EXISTS cyberlab_findings(
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        target_id TEXT NOT NULL,
        scan_id TEXT NOT NULL DEFAULT '',
        job_id TEXT NOT NULL DEFAULT '',
        tool_slug TEXT NOT NULL,
        agent_slug TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'general',
        severity TEXT NOT NULL DEFAULT 'informational',
        cvss REAL NOT NULL DEFAULT 0,
        owasp TEXT NOT NULL DEFAULT '',
        target TEXT NOT NULL DEFAULT '',
        timestamp TEXT NOT NULL DEFAULT '',
        evidence TEXT NOT NULL DEFAULT '',
        reproduction TEXT NOT NULL DEFAULT '',
        confidence TEXT NOT NULL DEFAULT 'possible',
        remediation TEXT NOT NULL DEFAULT '',
        verification_status TEXT NOT NULL DEFAULT 'unverified',
        verified_at TEXT NOT NULL DEFAULT '',
        verified_by TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'open',
        dedupe_key TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Evidence artefacts attached to a finding (raw tool output, headers, payloads).
    """CREATE TABLE IF NOT EXISTS cyberlab_evidence(
        id TEXT PRIMARY KEY,
        finding_id TEXT NOT NULL DEFAULT '',
        scan_id TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'text',
        label TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL DEFAULT '',
        sha256 TEXT NOT NULL DEFAULT '',
        redacted INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL
    )""",
    # Generated reports.
    """CREATE TABLE IF NOT EXISTS cyberlab_reports(
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        title TEXT NOT NULL,
        format TEXT NOT NULL DEFAULT 'markdown',
        body TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '',
        finding_count INTEGER NOT NULL DEFAULT 0,
        generated_by TEXT NOT NULL DEFAULT 'report-agent',
        created TEXT NOT NULL
    )""",
    # Audit log: every state-changing CyberLab action.
    """CREATE TABLE IF NOT EXISTS cyberlab_audit(
        id TEXT PRIMARY KEY,
        actor TEXT NOT NULL DEFAULT 'owner',
        action TEXT NOT NULL,
        entity_type TEXT NOT NULL DEFAULT '',
        entity_id TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '',
        outcome TEXT NOT NULL DEFAULT 'success',
        created TEXT NOT NULL
    )""",
    # User permissions for CyberLab actions.
    """CREATE TABLE IF NOT EXISTS cyberlab_permissions(
        id TEXT PRIMARY KEY,
        principal TEXT NOT NULL,
        capability TEXT NOT NULL,
        granted INTEGER NOT NULL DEFAULT 1,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Kali execution bridge: registered outbound-only agents.
    """CREATE TABLE IF NOT EXISTS cyberlab_kali_agents(
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        endpoint TEXT NOT NULL DEFAULT '',
        token_hash TEXT NOT NULL DEFAULT '',
        last_seen TEXT NOT NULL DEFAULT '',
        online INTEGER NOT NULL DEFAULT 0,
        capabilities TEXT NOT NULL DEFAULT '[]',
        tool_inventory TEXT NOT NULL DEFAULT '[]',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    # Kali execution logs, streamed line by line.
    """CREATE TABLE IF NOT EXISTS cyberlab_kali_runs(
        id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL,
        scan_id TEXT NOT NULL DEFAULT '',
        tool_slug TEXT NOT NULL DEFAULT '',
        command TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'queued',
        exit_code INTEGER,
        log TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        timeout_seconds INTEGER NOT NULL DEFAULT 120,
        cancelled INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL DEFAULT '',
        finished_at TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
    # Facial authentication research laboratory: synthetic identities only.
    """CREATE TABLE IF NOT EXISTS cyberlab_lab_subjects(
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        subject_ref TEXT NOT NULL,
        synthetic INTEGER NOT NULL DEFAULT 1,
        attributes TEXT NOT NULL DEFAULT '{}',
        created TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyberlab_lab_trials(
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        attack TEXT NOT NULL DEFAULT 'bonafide',
        attack_family TEXT NOT NULL DEFAULT 'none',
        matcher TEXT NOT NULL DEFAULT 'baseline',
        score REAL NOT NULL DEFAULT 0,
        threshold REAL NOT NULL DEFAULT 0,
        decision TEXT NOT NULL DEFAULT '',
        presentation_attack INTEGER NOT NULL DEFAULT 0,
        liveness_signal TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyberlab_lab_evaluations(
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        matcher TEXT NOT NULL DEFAULT 'baseline',
        trial_count INTEGER NOT NULL DEFAULT 0,
        bona_fide_count INTEGER NOT NULL DEFAULT 0,
        attack_count INTEGER NOT NULL DEFAULT 0,
        far REAL NOT NULL DEFAULT 0,
        frr REAL NOT NULL DEFAULT 0,
        equal_error_rate REAL NOT NULL DEFAULT 0,
        threshold REAL NOT NULL DEFAULT 0,
        attack_detection_rate REAL NOT NULL DEFAULT 0,
        apcer REAL NOT NULL DEFAULT 0,
        bpcer REAL NOT NULL DEFAULT 0,
        summary TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
    # Global emergency stop and runtime state (single row, id=1).
    """CREATE TABLE IF NOT EXISTS cyberlab_state(
        id INTEGER PRIMARY KEY,
        emergency_stop INTEGER NOT NULL DEFAULT 0,
        stop_reason TEXT NOT NULL DEFAULT '',
        kali_bridge_enabled INTEGER NOT NULL DEFAULT 0,
        updated TEXT NOT NULL
    )""",
    # Applied additive migrations, so a schema change runs exactly once.
    """CREATE TABLE IF NOT EXISTS cyberlab_migrations(
        id TEXT PRIMARY KEY,
        applied TEXT NOT NULL
    )""",
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS cyberlab_targets_project_idx ON cyberlab_targets(project_id)",
    "CREATE INDEX IF NOT EXISTS cyberlab_jobs_status_idx ON cyberlab_jobs(status)",
    "CREATE INDEX IF NOT EXISTS cyberlab_steps_job_idx ON cyberlab_job_steps(job_id)",
    "CREATE INDEX IF NOT EXISTS cyberlab_scans_target_idx ON cyberlab_scans(target_id)",
    "CREATE INDEX IF NOT EXISTS cyberlab_findings_severity_idx ON cyberlab_findings(severity)",
    "CREATE INDEX IF NOT EXISTS cyberlab_findings_target_idx ON cyberlab_findings(target_id)",
    "CREATE INDEX IF NOT EXISTS cyberlab_evidence_finding_idx ON cyberlab_evidence(finding_id)",
    "CREATE INDEX IF NOT EXISTS cyberlab_audit_created_idx ON cyberlab_audit(created)",
    "CREATE INDEX IF NOT EXISTS cyberlab_lab_trials_subject_idx ON cyberlab_lab_trials(subject_id)",
)


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex


@contextmanager
def connection() -> Iterator[Any]:
    """Open the shared AgentForge workspace connection.

    The schema is created lazily on first use so a module can be imported,
    tested or called from a worker without depending on application startup
    ordering. ``ensure_schema`` is idempotent and cheap after the first call.
    """
    if not _SCHEMA_READY:
        ensure_schema()
    with connect(DB) as conn:
        yield conn


_SCHEMA_READY = False


def ensure_schema() -> list[str]:
    """Create every CyberLab table and index. Safe to call on every startup."""
    global _SCHEMA_READY
    created: list[str] = []
    with connect(DB) as conn:
        for statement in TABLES:
            conn.execute(statement)
            created.append(statement.split()[5])
        for statement in INDEXES:
            conn.execute(statement)
        conn.execute(
            "INSERT OR IGNORE INTO cyberlab_state(id,updated) VALUES(1,?)", (stamp(),)
        )
    _SCHEMA_READY = True
    return created


def migration_applied(migration_id: str) -> bool:
    with connection() as conn:
        row = conn.execute(
            "SELECT id FROM cyberlab_migrations WHERE id=?", (migration_id,)
        ).fetchone()
    return bool(row)


def record_migration(migration_id: str) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO cyberlab_migrations(id,applied) VALUES(?,?)",
            (migration_id, stamp()),
        )


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------
def audit(
    action: str,
    *,
    actor: str = "owner",
    entity_type: str = "",
    entity_id: str = "",
    detail: str = "",
    outcome: str = "success",
) -> str:
    """Append one immutable audit record. Never raises into the caller's flow."""
    ident = new_id()
    try:
        with connection() as conn:
            conn.execute(
                "INSERT INTO cyberlab_audit(id,actor,action,entity_type,entity_id,detail,outcome,created)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (ident, actor, action, entity_type, entity_id, detail[:4000], outcome, stamp()),
            )
    except Exception:
        # Audit logging must never break the operation it describes.
        return ""
    return ident


def list_audit(limit: int = 100) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    with connection() as conn:
        rows = conn.execute(
            "SELECT id,actor,action,entity_type,entity_id,detail,outcome,created"
            " FROM cyberlab_audit ORDER BY created DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Runtime state
# ---------------------------------------------------------------------------
def read_state() -> dict:
    with connection() as conn:
        row = conn.execute(
            "SELECT emergency_stop,stop_reason,kali_bridge_enabled,updated"
            " FROM cyberlab_state WHERE id=1"
        ).fetchone()
    if not row:
        return {
            "emergency_stop": 0,
            "stop_reason": "",
            "kali_bridge_enabled": 0,
            "updated": stamp(),
        }
    return dict(row)


def write_state(**fields: Any) -> dict:
    current = read_state()
    current.update({k: v for k, v in fields.items() if v is not None})
    with connection() as conn:
        conn.execute(
            "UPDATE cyberlab_state SET emergency_stop=?,stop_reason=?,"
            "kali_bridge_enabled=?,updated=? WHERE id=1",
            (
                int(bool(current["emergency_stop"])),
                str(current["stop_reason"])[:400],
                int(bool(current["kali_bridge_enabled"])),
                stamp(),
            ),
        )
    return read_state()


def encode(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


def decode(raw: Any, fallback: Any = None) -> Any:
    if raw in (None, "", "{}", "[]"):
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback