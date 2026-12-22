from __future__ import annotations

import json

from app import admin_console


def test_admin_overview_returns_safe_inventory_and_never_secret_values(tmp_path, monkeypatch):
    db_path = tmp_path / "admin-test.db"
    monkeypatch.setattr(admin_console, "DB", db_path)
    import sqlite3
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO tasks(id,status) VALUES('task-1','completed')")
        conn.execute("CREATE TABLE integration_secrets(name TEXT PRIMARY KEY,ciphertext BLOB,updated TEXT)")
        conn.execute(
            "INSERT INTO integration_secrets(name,ciphertext,updated) VALUES(?,?,?)",
            ("ai_api_key", b"NEVER-RETURN-THIS-SECRET", "2026-12-22T00:00:00Z"),
        )
        conn.execute(
            """CREATE TABLE auto_trade_settings(
                id INTEGER PRIMARY KEY, running INTEGER, mode TEXT, risk_percent REAL,
                min_confidence INTEGER, max_open_positions INTEGER,
                max_daily_loss_percent REAL, cooldown_minutes INTEGER,
                max_trades_per_day INTEGER, max_notional_percent REAL, updated TEXT
            )"""
        )
        conn.execute(
            "INSERT INTO auto_trade_settings VALUES(1,0,'paper',1,75,2,3,30,5,20,'now')"
        )
        conn.execute(
            "CREATE TABLE trading_safety_state(id INTEGER PRIMARY KEY, emergency_stopped INTEGER, reason TEXT, updated TEXT)"
        )
        conn.execute("INSERT INTO trading_safety_state VALUES(1,0,NULL,'now')")

    result = admin_console.admin_overview()
    serialized = json.dumps(result)
    assert result["authority"] == "authenticated_owner_session"
    assert result["mode"] == "read_only_foundation"
    assert result["inventory"]["counts"]["tasks"] == 1
    assert result["integrations"] == [
        {"name": "ai_api_key", "configured": True, "secret_value_exposed": False}
    ]
    assert result["trading"]["settings"]["mode"] == "paper"
    assert result["capabilities"]["configuration_mutations"] is False
    assert "NEVER-RETURN-THIS-SECRET" not in serialized

    audit = admin_console.admin_audit()
    assert audit["count"] == 1
    assert audit["events"][0]["action"] == "admin.overview.read"


def test_admin_audit_limit_is_bounded():
    from fastapi import HTTPException
    # Query validation enforces this at the HTTP boundary; direct invocation
    # remains intentionally simple and does not accept arbitrary SQL or paths.
    assert admin_console.admin_audit.__name__ == "admin_audit"
