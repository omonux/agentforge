"""OMONUX CYBER persistence layer.

Additive tables owned by the cybersecurity department. They use the ``cyber_``
prefix, never alter existing AgentForge tables, and reuse the workspace database
adapter (SQLite in development, PostgreSQL in production).
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

_READY_PATHS: set[str] = set()

TABLES: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS cyber_providers(
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL,
        model TEXT NOT NULL,
        api_key_cipher TEXT NOT NULL DEFAULT '',
        timeout_seconds INTEGER NOT NULL DEFAULT 45,
        max_retries INTEGER NOT NULL DEFAULT 2,
        is_active INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_settings(
        id INTEGER PRIMARY KEY,
        active_provider_id TEXT NOT NULL DEFAULT '',
        memory_window INTEGER NOT NULL DEFAULT 20,
        temperature REAL NOT NULL DEFAULT 0.2,
        updated TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_conversations(
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT 'New investigation',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_messages(
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        meta TEXT NOT NULL DEFAULT '{}',
        created TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_tasks(
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        intent TEXT NOT NULL DEFAULT 'general_question',
        objective TEXT NOT NULL,
        provider TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'queued',
        plan TEXT NOT NULL DEFAULT '{}',
        result TEXT NOT NULL DEFAULT '{}',
        severity TEXT NOT NULL DEFAULT 'info',
        summary TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_task_steps(
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL,
        seq INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL,
        tool TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'completed',
        detail TEXT NOT NULL DEFAULT '',
        output TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_reports(
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL DEFAULT '',
        conversation_id TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'security-assessment',
        severity TEXT NOT NULL DEFAULT 'info',
        summary TEXT NOT NULL DEFAULT '',
        findings TEXT NOT NULL DEFAULT '[]',
        body TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_executions(
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL DEFAULT '',
        tool TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'completed',
        input_preview TEXT NOT NULL DEFAULT '',
        output_preview TEXT NOT NULL DEFAULT '',
        duration_ms INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_memory(
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'note',
        content TEXT NOT NULL,
        created TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_findings(
        id TEXT PRIMARY KEY,
        fingerprint TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'info',
        status TEXT NOT NULL DEFAULT 'new',
        triage_note TEXT NOT NULL DEFAULT '',
        location TEXT NOT NULL DEFAULT '',
        evidence TEXT NOT NULL DEFAULT '',
        explanation TEXT NOT NULL DEFAULT '',
        remediation TEXT NOT NULL DEFAULT '',
        confidence TEXT NOT NULL DEFAULT 'possible',
        owasp TEXT NOT NULL DEFAULT '',
        source_intent TEXT NOT NULL DEFAULT '',
        first_report_id TEXT NOT NULL DEFAULT '',
        last_report_id TEXT NOT NULL DEFAULT '',
        occurrences INTEGER NOT NULL DEFAULT 1,
        first_seen TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS cyber_agent_events(
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL,
        seq INTEGER NOT NULL DEFAULT 0,
        agent TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'completed',
        detail TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL
    )""",
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS cyber_messages_conv_idx ON cyber_messages(conversation_id)",
    "CREATE INDEX IF NOT EXISTS cyber_tasks_conv_idx ON cyber_tasks(conversation_id)",
    "CREATE INDEX IF NOT EXISTS cyber_steps_task_idx ON cyber_task_steps(task_id)",
    "CREATE INDEX IF NOT EXISTS cyber_reports_task_idx ON cyber_reports(task_id)",
    "CREATE INDEX IF NOT EXISTS cyber_executions_task_idx ON cyber_executions(task_id)",
    "CREATE INDEX IF NOT EXISTS cyber_memory_conv_idx ON cyber_memory(conversation_id)",
    "CREATE INDEX IF NOT EXISTS cyber_findings_status_idx ON cyber_findings(status)",
    "CREATE INDEX IF NOT EXISTS cyber_findings_severity_idx ON cyber_findings(severity)",
    "CREATE INDEX IF NOT EXISTS cyber_agent_events_task_idx ON cyber_agent_events(task_id)",
)


class SecretStorageUnavailable(RuntimeError):
    pass


def _db():
    # Lazy import avoids a module cycle while still honouring main.DB overrides
    # (including the test suite's temporary database path).
    from .main import db

    return db()


def _main_db_path() -> str:
    from .main import DB

    return str(DB)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex


def encode(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


def decode(raw: Any, fallback: Any = None) -> Any:
    if raw in (None, "", "{}", "[]"):
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def ensure_schema() -> None:
    path = _main_db_path()
    if path in _READY_PATHS:
        return
    with _db() as conn:
        for statement in TABLES:
            conn.execute(statement)
        for statement in INDEXES:
            conn.execute(statement)
        conn.execute(
            "INSERT OR IGNORE INTO cyber_settings(id,active_provider_id,memory_window,temperature,updated)"
            " VALUES(1,'',20,0.2,?)",
            (now(),),
        )
    _READY_PATHS.add(path)


# ---------------------------------------------------------------------------
# Secret encryption (reuses the workspace Fernet key, never stores plaintext)
# ---------------------------------------------------------------------------
def _fernet() -> Fernet:
    key = os.getenv("SECRET_ENCRYPTION_KEY", "").strip()
    if not key:
        raise SecretStorageUnavailable(
            "SECRET_ENCRYPTION_KEY is not configured. Set it before saving a provider API key."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise SecretStorageUnavailable("SECRET_ENCRYPTION_KEY is not a valid Fernet key.")


def encrypt_secret(value: str) -> str:
    if not value:
        return ""
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(cipher: str) -> str:
    if not cipher:
        return ""
    try:
        return _fernet().decrypt(cipher.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeEncodeError):
        raise SecretStorageUnavailable(
            "A stored CYBER provider key could not be decrypted. Verify SECRET_ENCRYPTION_KEY."
        )


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------
_PROVIDER_FIELDS = (
    "id,name,base_url,model,api_key_cipher,timeout_seconds,max_retries,is_active,created,updated"
)


def _public_provider(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["has_api_key"] = bool(item.pop("api_key_cipher", ""))
    item["is_active"] = bool(item.get("is_active"))
    return item


def list_providers() -> list[dict[str, Any]]:
    ensure_schema()
    with _db() as conn:
        rows = conn.execute(
            f"SELECT {_PROVIDER_FIELDS} FROM cyber_providers ORDER BY created ASC"
        ).fetchall()
    return [_public_provider(row) for row in rows]


def get_provider(ident: str, include_secret: bool = False) -> dict[str, Any] | None:
    ensure_schema()
    with _db() as conn:
        row = conn.execute(
            f"SELECT {_PROVIDER_FIELDS} FROM cyber_providers WHERE id=?", (ident,)
        ).fetchone()
    if not row:
        return None
    if include_secret:
        item = dict(row)
        item["api_key"] = decrypt_secret(item.pop("api_key_cipher", ""))
        item["is_active"] = bool(item.get("is_active"))
        return item
    return _public_provider(row)


def create_provider(
    *,
    name: str,
    base_url: str,
    model: str,
    api_key: str = "",
    timeout_seconds: int = 45,
    max_retries: int = 2,
    activate: bool = False,
) -> dict[str, Any]:
    ensure_schema()
    ident = new_id()
    ts = now()
    cipher = encrypt_secret(api_key) if api_key else ""
    with _db() as conn:
        if activate:
            conn.execute("UPDATE cyber_providers SET is_active=0, updated=?", (ts,))
        conn.execute(
            "INSERT INTO cyber_providers(id,name,base_url,model,api_key_cipher,timeout_seconds,"
            "max_retries,is_active,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                name.strip()[:120],
                base_url.strip().rstrip("/"),
                model.strip()[:160],
                cipher,
                max(5, min(int(timeout_seconds), 300)),
                max(1, min(int(max_retries), 5)),
                int(bool(activate)),
                ts,
                ts,
            ),
        )
        if activate:
            conn.execute(
                "UPDATE cyber_settings SET active_provider_id=?, updated=? WHERE id=1",
                (ident, ts),
            )
    return get_provider(ident) or {}


def update_provider(ident: str, **fields: Any) -> dict[str, Any] | None:
    current = get_provider(ident)
    if not current:
        return None
    ensure_schema()
    updates: dict[str, Any] = {}
    for key in ("name", "base_url", "model"):
        if key in fields and fields[key] is not None:
            value = str(fields[key]).strip()
            if key == "base_url":
                value = value.rstrip("/")
            updates[key] = value[:200] if key != "model" else value[:160]
    if "timeout_seconds" in fields and fields["timeout_seconds"] is not None:
        updates["timeout_seconds"] = max(5, min(int(fields["timeout_seconds"]), 300))
    if "max_retries" in fields and fields["max_retries"] is not None:
        updates["max_retries"] = max(1, min(int(fields["max_retries"]), 5))
    if "api_key" in fields and fields["api_key"] is not None:
        value = str(fields["api_key"]).strip()
        updates["api_key_cipher"] = encrypt_secret(value) if value else ""
    if not updates:
        return current
    updates["updated"] = now()
    assignments = ", ".join(f"{key}=?" for key in updates)
    with _db() as conn:
        conn.execute(
            f"UPDATE cyber_providers SET {assignments} WHERE id=?",
            tuple(updates.values()) + (ident,),
        )
    return get_provider(ident)


def delete_provider(ident: str) -> bool:
    ensure_schema()
    with _db() as conn:
        conn.execute(
            "UPDATE cyber_settings SET active_provider_id='', updated=? WHERE id=1 AND active_provider_id=?",
            (now(), ident),
        )
        cur = conn.execute("DELETE FROM cyber_providers WHERE id=?", (ident,))
        return bool(cur.rowcount)


def activate_provider(ident: str) -> dict[str, Any] | None:
    provider = get_provider(ident)
    if not provider:
        return None
    ensure_schema()
    ts = now()
    with _db() as conn:
        conn.execute("UPDATE cyber_providers SET is_active=0, updated=?", (ts,))
        conn.execute("UPDATE cyber_providers SET is_active=1, updated=? WHERE id=?", (ts, ident))
        conn.execute(
            "UPDATE cyber_settings SET active_provider_id=?, updated=? WHERE id=1",
            (ident, ts),
        )
    return get_provider(ident)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def get_settings() -> dict[str, Any]:
    ensure_schema()
    with _db() as conn:
        row = conn.execute(
            "SELECT active_provider_id,memory_window,temperature,updated FROM cyber_settings WHERE id=1"
        ).fetchone()
    if not row:
        return {"active_provider_id": "", "memory_window": 20, "temperature": 0.2, "updated": now()}
    return dict(row)


def update_settings(
    *, active_provider_id: str | None = None, memory_window: int | None = None, temperature: float | None = None
) -> dict[str, Any]:
    ensure_schema()
    current = get_settings()
    active = current["active_provider_id"] if active_provider_id is None else active_provider_id
    window = current["memory_window"] if memory_window is None else max(4, min(int(memory_window), 60))
    temp = current["temperature"] if temperature is None else max(0.0, min(float(temperature), 1.0))
    ts = now()
    with _db() as conn:
        conn.execute(
            "UPDATE cyber_settings SET active_provider_id=?,memory_window=?,temperature=?,updated=? WHERE id=1",
            (active, window, temp, ts),
        )
    with _db() as conn:
        if active:
            conn.execute("UPDATE cyber_providers SET is_active=0 WHERE id<>?", (active,))
            conn.execute("UPDATE cyber_providers SET is_active=1 WHERE id=?", (active,))
        else:
            conn.execute("UPDATE cyber_providers SET is_active=0")
    return get_settings()


# ---------------------------------------------------------------------------
# Conversations & messages
# ---------------------------------------------------------------------------
def create_conversation(title: str = "New investigation") -> dict[str, Any]:
    ensure_schema()
    ident = new_id()
    ts = now()
    with _db() as conn:
        conn.execute(
            "INSERT INTO cyber_conversations(id,title,created,updated) VALUES(?,?,?,?)",
            (ident, (title or "New investigation").strip()[:120], ts, ts),
        )
    return get_conversation(ident) or {}


def get_conversation(ident: str) -> dict[str, Any] | None:
    ensure_schema()
    with _db() as conn:
        row = conn.execute(
            "SELECT id,title,created,updated FROM cyber_conversations WHERE id=?", (ident,)
        ).fetchone()
    return dict(row) if row else None


def list_conversations(limit: int = 50) -> list[dict[str, Any]]:
    ensure_schema()
    limit = max(1, min(int(limit), 200))
    with _db() as conn:
        rows = conn.execute(
            "SELECT c.id,c.title,c.created,c.updated,"
            " (SELECT COUNT(*) FROM cyber_messages m WHERE m.conversation_id=c.id) AS message_count"
            " FROM cyber_conversations c ORDER BY c.updated DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def touch_conversation(ident: str, title: str | None = None) -> None:
    ts = now()
    with _db() as conn:
        if title:
            conn.execute(
                "UPDATE cyber_conversations SET updated=?, title=? WHERE id=?",
                (ts, title[:120], ident),
            )
        else:
            conn.execute("UPDATE cyber_conversations SET updated=? WHERE id=?", (ts, ident))


def delete_conversation(ident: str) -> bool:
    ensure_schema()
    with _db() as conn:
        cur = conn.execute("DELETE FROM cyber_conversations WHERE id=?", (ident,))
        conn.execute("DELETE FROM cyber_messages WHERE conversation_id=?", (ident,))
        conn.execute("DELETE FROM cyber_memory WHERE conversation_id=?", (ident,))
        return bool(cur.rowcount)


def add_message(conversation_id: str, role: str, content: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    ensure_schema()
    ident = new_id()
    ts = now()
    with _db() as conn:
        conn.execute(
            "INSERT INTO cyber_messages(id,conversation_id,role,content,meta,created) VALUES(?,?,?,?,?,?)",
            (ident, conversation_id, role, content, encode(meta or {}), ts),
        )
    touch_conversation(conversation_id)
    return {"id": ident, "conversation_id": conversation_id, "role": role, "content": content, "meta": meta or {}, "created": ts}


def list_messages(conversation_id: str, limit: int = 200) -> list[dict[str, Any]]:
    ensure_schema()
    limit = max(1, min(int(limit), 500))
    with _db() as conn:
        rows = conn.execute(
            "SELECT id,conversation_id,role,content,meta,created FROM cyber_messages"
            " WHERE conversation_id=? ORDER BY created ASC, rowid ASC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["meta"] = decode(item.get("meta"), {})
        result.append(item)
    return result


def recent_messages(conversation_id: str, limit: int) -> list[dict[str, Any]]:
    messages = list_messages(conversation_id, 500)
    return messages[-max(0, limit):]


def add_memory(conversation_id: str, content: str, kind: str = "note") -> None:
    ensure_schema()
    with _db() as conn:
        conn.execute(
            "INSERT INTO cyber_memory(id,conversation_id,kind,content,created) VALUES(?,?,?,?,?)",
            (new_id(), conversation_id, kind, content[:2000], now()),
        )


def list_memory(conversation_id: str, limit: int = 10) -> list[dict[str, Any]]:
    ensure_schema()
    with _db() as conn:
        rows = conn.execute(
            "SELECT id,kind,content,created FROM cyber_memory WHERE conversation_id=?"
            " ORDER BY created DESC LIMIT ?",
            (conversation_id, max(1, min(int(limit), 50))),
        ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Tasks, steps, reports, executions
# ---------------------------------------------------------------------------
def create_task(
    *,
    conversation_id: str,
    title: str,
    intent: str,
    objective: str,
    provider: str = "",
) -> dict[str, Any]:
    ensure_schema()
    ident = new_id()
    ts = now()
    with _db() as conn:
        conn.execute(
            "INSERT INTO cyber_tasks(id,conversation_id,title,intent,objective,provider,status,plan,result,"
            "severity,summary,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                conversation_id,
                title[:160],
                intent,
                objective[:20000],
                provider[:160],
                "queued",
                "{}",
                "{}",
                "info",
                "",
                ts,
                ts,
            ),
        )
    return get_task(ident) or {}


def update_task(ident: str, **fields: Any) -> dict[str, Any] | None:
    ensure_schema()
    allowed = {"title", "status", "plan", "result", "severity", "summary", "provider"}
    updates: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key in ("plan", "result"):
            updates[key] = encode(value)
        else:
            updates[key] = value
    if not updates:
        return get_task(ident)
    updates["updated"] = now()
    assignments = ", ".join(f"{key}=?" for key in updates)
    with _db() as conn:
        conn.execute(
            f"UPDATE cyber_tasks SET {assignments} WHERE id=?",
            tuple(updates.values()) + (ident,),
        )
    return get_task(ident)


def _public_task(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["plan"] = decode(item.get("plan"), {})
    item["result"] = decode(item.get("result"), {})
    return item


def get_task(ident: str) -> dict[str, Any] | None:
    ensure_schema()
    with _db() as conn:
        row = conn.execute(
            "SELECT id,conversation_id,title,intent,objective,provider,status,plan,result,severity,"
            "summary,created,updated FROM cyber_tasks WHERE id=?",
            (ident,),
        ).fetchone()
    return _public_task(row) if row else None


def list_tasks(limit: int = 50, conversation_id: str = "") -> list[dict[str, Any]]:
    ensure_schema()
    limit = max(1, min(int(limit), 200))
    with _db() as conn:
        if conversation_id:
            rows = conn.execute(
                "SELECT id,conversation_id,title,intent,objective,provider,status,plan,result,severity,"
                "summary,created,updated FROM cyber_tasks WHERE conversation_id=? ORDER BY created DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id,conversation_id,title,intent,objective,provider,status,plan,result,severity,"
                "summary,created,updated FROM cyber_tasks ORDER BY created DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_public_task(row) for row in rows]


def add_step(
    task_id: str, seq: int, title: str, tool: str = "", status: str = "completed", detail: str = "", output: str = ""
) -> None:
    ensure_schema()
    with _db() as conn:
        conn.execute(
            "INSERT INTO cyber_task_steps(id,task_id,seq,title,tool,status,detail,output,created)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (new_id(), task_id, seq, title[:160], tool[:80], status, detail[:4000], output[:8000], now()),
        )


def list_steps(task_id: str) -> list[dict[str, Any]]:
    ensure_schema()
    with _db() as conn:
        rows = conn.execute(
            "SELECT id,task_id,seq,title,tool,status,detail,output,created FROM cyber_task_steps"
            " WHERE task_id=? ORDER BY seq ASC, created ASC",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def create_report(
    *,
    task_id: str,
    conversation_id: str,
    title: str,
    kind: str,
    severity: str,
    summary: str,
    findings: list[dict[str, Any]],
    body: str,
) -> dict[str, Any]:
    ensure_schema()
    ident = new_id()
    ts = now()
    with _db() as conn:
        conn.execute(
            "INSERT INTO cyber_reports(id,task_id,conversation_id,title,kind,severity,summary,findings,body,created)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                task_id,
                conversation_id,
                title[:200],
                kind[:60],
                severity[:20],
                summary[:4000],
                encode(findings),
                body,
                ts,
            ),
        )
    return get_report(ident) or {}


def _public_report(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["findings"] = decode(item.get("findings"), [])
    return item


def get_report(ident: str) -> dict[str, Any] | None:
    ensure_schema()
    with _db() as conn:
        row = conn.execute(
            "SELECT id,task_id,conversation_id,title,kind,severity,summary,findings,body,created"
            " FROM cyber_reports WHERE id=?",
            (ident,),
        ).fetchone()
    return _public_report(row) if row else None


def list_reports(limit: int = 50, conversation_id: str = "") -> list[dict[str, Any]]:
    ensure_schema()
    limit = max(1, min(int(limit), 200))
    with _db() as conn:
        if conversation_id:
            rows = conn.execute(
                "SELECT id,task_id,conversation_id,title,kind,severity,summary,findings,body,created"
                " FROM cyber_reports WHERE conversation_id=? ORDER BY created DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id,task_id,conversation_id,title,kind,severity,summary,findings,body,created"
                " FROM cyber_reports ORDER BY created DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_public_report(row) for row in rows]


def add_execution(
    *, task_id: str, tool: str, status: str, input_preview: str, output_preview: str, duration_ms: int
) -> dict[str, Any]:
    ensure_schema()
    ident = new_id()
    ts = now()
    with _db() as conn:
        conn.execute(
            "INSERT INTO cyber_executions(id,task_id,tool,status,input_preview,output_preview,duration_ms,created)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                ident,
                task_id,
                tool[:80],
                status[:40],
                input_preview[:600],
                output_preview[:900],
                max(0, int(duration_ms)),
                ts,
            ),
        )
    return {
        "id": ident,
        "task_id": task_id,
        "tool": tool,
        "status": status,
        "input_preview": input_preview[:600],
        "output_preview": output_preview[:900],
        "duration_ms": max(0, int(duration_ms)),
        "created": ts,
    }


def list_executions(limit: int = 100) -> list[dict[str, Any]]:
    ensure_schema()
    limit = max(1, min(int(limit), 300))
    with _db() as conn:
        rows = conn.execute(
            "SELECT id,task_id,tool,status,input_preview,output_preview,duration_ms,created"
            " FROM cyber_executions ORDER BY created DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Finding lifecycle (cross-report dedupe + triage)
# ---------------------------------------------------------------------------
_FINDING_FIELDS = (
    "id,fingerprint,title,severity,status,triage_note,location,evidence,explanation,"
    "remediation,confidence,owasp,source_intent,first_report_id,last_report_id,occurrences,"
    "first_seen,updated"
)


def register_report_findings(
    report_id: str, task_id: str, intent: str, findings: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Persist findings from a report, deduplicating by stable fingerprint."""
    from . import cyber_triage

    ensure_schema()
    saved_ids: list[str] = []
    ts = now()
    with _db() as conn:
        for finding in findings or []:
            if not isinstance(finding, dict):
                continue
            fp = str(finding.get("fingerprint") or cyber_triage.fingerprint(finding, intent))
            existing = conn.execute(
                "SELECT id,occurrences FROM cyber_findings WHERE fingerprint=?", (fp,)
            ).fetchone()
            if existing:
                current = dict(existing)
                conn.execute(
                    "UPDATE cyber_findings SET occurrences=?, last_report_id=?, updated=? WHERE id=?",
                    (int(current.get("occurrences") or 1) + 1, report_id, ts, current["id"]),
                )
                saved_ids.append(str(current["id"]))
                continue
            ident = new_id()
            conn.execute(
                "INSERT INTO cyber_findings(id,fingerprint,title,severity,status,triage_note,location,"
                "evidence,explanation,remediation,confidence,owasp,source_intent,first_report_id,"
                "last_report_id,occurrences,first_seen,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    fp,
                    str(finding.get("title") or "Finding")[:200],
                    str(finding.get("severity") or "info").lower()[:20],
                    "new",
                    "",
                    str(finding.get("location") or "")[:200],
                    str(finding.get("evidence") or "")[:600],
                    str(finding.get("explanation") or "")[:1200],
                    str(finding.get("remediation") or "")[:1200],
                    str(finding.get("confidence") or "possible")[:20],
                    str(finding.get("owasp") or "")[:30],
                    str(intent or "")[:60],
                    report_id,
                    report_id,
                    1,
                    ts,
                    ts,
                ),
            )
            saved_ids.append(ident)
    return [get_finding(ident) or {} for ident in saved_ids]


def _public_finding(row: Any) -> dict[str, Any]:
    return dict(row)


def get_finding(ident: str) -> dict[str, Any] | None:
    ensure_schema()
    with _db() as conn:
        row = conn.execute(
            f"SELECT {_FINDING_FIELDS} FROM cyber_findings WHERE id=?", (ident,)
        ).fetchone()
        if not row:
            row = conn.execute(
                f"SELECT {_FINDING_FIELDS} FROM cyber_findings WHERE fingerprint=?", (ident,)
            ).fetchone()
    return _public_finding(row) if row else None


def list_findings(
    limit: int = 100, status: str = "", severity: str = "", search: str = ""
) -> list[dict[str, Any]]:
    ensure_schema()
    limit = max(1, min(int(limit), 500))
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status=?")
        params.append(status)
    if severity:
        clauses.append("severity=?")
        params.append(severity)
    if search:
        clauses.append("(title LIKE ? OR explanation LIKE ? OR location LIKE ?)")
        needle = f"%{search[:100]}%"
        params.extend([needle, needle, needle])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    query = (
        f"SELECT {_FINDING_FIELDS} FROM cyber_findings{where} ORDER BY updated DESC LIMIT ?"
    )
    params.append(limit)
    with _db() as conn:
        rows = conn.execute(query, tuple(params)).fetchall()
    return [_public_finding(row) for row in rows]


def update_finding(ident: str, *, status: str, note: str | None = None) -> dict[str, Any] | None:
    from . import cyber_triage

    ensure_schema()
    status = (status or "").strip().lower()
    if status not in cyber_triage.STATUSES:
        raise ValueError("Unsupported triage status.")
    current = get_finding(ident)
    if not current:
        return None
    ts = now()
    if note is None:
        conn_note = current.get("triage_note", "")
    else:
        conn_note = note.strip()[:2000]
    with _db() as conn:
        conn.execute(
            "UPDATE cyber_findings SET status=?, triage_note=?, updated=? WHERE id=?",
            (status, conn_note, ts, current["id"]),
        )
    return get_finding(current["id"])


def findings_summary() -> dict[str, Any]:
    from . import cyber_triage

    ensure_schema()
    with _db() as conn:
        rows = conn.execute(f"SELECT {_FINDING_FIELDS} FROM cyber_findings").fetchall()
    findings = [_public_finding(row) for row in rows]
    summary = cyber_triage.triage_summary(findings)
    summary["open_by_severity"] = {
        level: sum(
            1
            for f in findings
            if str(f.get("severity")) == level
            and str(f.get("status") or "new") not in ("fixed", "false_positive", "risk_accepted")
        )
        for level in ("critical", "high", "medium", "low", "info")
    }
    return summary


# ---------------------------------------------------------------------------
# Agent campaign transcript
# ---------------------------------------------------------------------------
def add_agent_events(task_id: str, events: list[dict[str, Any]]) -> None:
    if not events:
        return
    ensure_schema()
    ts = now()
    with _db() as conn:
        for event in events:
            conn.execute(
                "INSERT INTO cyber_agent_events(id,task_id,seq,agent,role,action,status,detail,created)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    new_id(),
                    task_id,
                    int(event.get("seq") or 0),
                    str(event.get("agent") or "agent")[:60],
                    str(event.get("role") or "")[:120],
                    str(event.get("action") or "")[:200],
                    str(event.get("status") or "completed")[:30],
                    str(event.get("detail") or "")[:800],
                    ts,
                ),
            )


def list_agent_events(task_id: str) -> list[dict[str, Any]]:
    ensure_schema()
    with _db() as conn:
        rows = conn.execute(
            "SELECT id,task_id,seq,agent,role,action,status,detail,created FROM cyber_agent_events"
            " WHERE task_id=? ORDER BY seq ASC, created ASC",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]
