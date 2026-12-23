"""Owner-authenticated, read-only administration surface.

This module deliberately exposes operational metadata, never credential values,
raw environment variables, arbitrary SQL, or arbitrary filesystem access. The
application's private-workspace middleware protects every route in this router.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Query

from .database import connect

router = APIRouter(prefix="/api/v1/admin", tags=["owner-admin"])
DB = Path(os.getenv("DATABASE_PATH", "./agentforge.db"))

# Fixed identifiers only: never accept a table name from an HTTP request.
COUNTABLE_TABLES = (
    "tasks",
    "leads",
    "tickets",
    "content_items",
    "workflows",
    "paper_trades",
    "auto_trade_positions",
    "auto_trade_events",
    "backtests",
    "agent_orchestrations",
    "agent_tasks",
)
SECRET_NAMES = {
    "ai_api_key", "ai_backup_api_key", "youtube_client_secret",
    "youtube_refresh_token", "telegram_bot_token", "binance_api_secret",
    "bybit_api_secret", "openai_api_key",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tables(conn) -> set[str]:
    return {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }


def _audit(conn, action: str, details: dict | None = None) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS admin_audit_events (
            id TEXT PRIMARY KEY,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    # Details are intentionally limited to non-sensitive metadata.
    import json
    conn.execute(
        "INSERT INTO admin_audit_events(id,actor,action,details,created_at) VALUES(?,?,?,?,?)",
        (str(uuid.uuid4()), "owner_session", action,
         json.dumps(details or {}, separators=(",", ":"), sort_keys=True), _now()),
    )


@router.get("/overview")
def admin_overview():
    """Return a safe inventory and health snapshot for the signed-in owner."""
    with connect(DB) as conn:
        tables = _tables(conn)
        counts = {}
        for table in COUNTABLE_TABLES:
            if table in tables:
                counts[table] = int(conn.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0])
        integration_names = []
        if "integration_secrets" in tables:
            integration_names = [
                row["name"] for row in conn.execute(
                    "SELECT name FROM integration_secrets ORDER BY name"
                ).fetchall()
            ]
        trading = None
        if "auto_trade_settings" in tables:
            row = conn.execute(
                """SELECT running, mode, risk_percent, min_confidence,
                          max_open_positions, max_daily_loss_percent,
                          cooldown_minutes, max_trades_per_day,
                          max_notional_percent, updated
                   FROM auto_trade_settings WHERE id=1"""
            ).fetchone()
            if row:
                trading = dict(row)
        safety = None
        if "trading_safety_state" in tables:
            row = conn.execute(
                "SELECT emergency_stopped, reason, updated FROM trading_safety_state WHERE id=1"
            ).fetchone()
            if row:
                safety = dict(row)
        _audit(conn, "admin.overview.read", {
            "table_count": len(tables),
            "integration_count": len(integration_names),
        })

    # Only names and connection presence are returned. Credential material is never read.
    integrations = [
        {"name": name, "configured": True, "secret_value_exposed": False}
        for name in integration_names
    ]
    return {
        "authority": "authenticated_owner_session",
        "mode": "owner_admin_with_audited_record_updates",
        "capabilities": {
            "workspace_inventory": True,
            "operational_counts": True,
            "integration_presence": True,
            "paper_trading_status": trading is not None,
            "audit_history": True,
            "supported_record_updates": True,
            "record_deletion": False,
            "configuration_mutations": False,
            "production_deployments": False,
            "secret_readback": False,
            "live_financial_execution": False,
        },
        "inventory": {
            "tables": sorted(tables),
            "counts": counts,
        },
        "integrations": integrations,
        "trading": {"settings": trading, "safety": safety},
        "generated_at": _now(),
    }


@router.get("/audit")
def admin_audit(limit: int = Query(default=50, ge=1, le=200)):
    """Return recent admin audit metadata; never return credentials or payloads."""
    with connect(DB) as conn:
        tables = _tables(conn)
        if "admin_audit_events" not in tables:
            return {"events": [], "count": 0}
        rows = conn.execute(
            """SELECT id, actor, action, details, created_at
               FROM admin_audit_events ORDER BY created_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        import json
        events = []
        for row in rows:
            try:
                details = json.loads(row["details"])
            except (TypeError, ValueError):
                details = {}
            events.append({
                "id": row["id"],
                "actor": row["actor"],
                "action": row["action"],
                "details": details,
                "created_at": row["created_at"],
            })
    return {"events": events, "count": len(events)}
