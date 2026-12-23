import asyncio
import sqlite3

from app import main


def _workspace_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE leads (id TEXT PRIMARY KEY, name TEXT, email TEXT, company TEXT, stage TEXT, notes TEXT, created TEXT, updated TEXT)"
        )
        conn.execute(
            "INSERT INTO leads VALUES ('lead-123', 'Ada Lovelace', 'ada@example.com', 'Analytical Engines', 'new', '', 'now', 'now')"
        )
        conn.execute(
            "CREATE TABLE tickets (id TEXT PRIMARY KEY, customer TEXT, email TEXT, subject TEXT, message TEXT, status TEXT, priority TEXT, reply_draft TEXT, created TEXT, updated TEXT)"
        )
        conn.execute(
            "INSERT INTO tickets VALUES ('ticket-123', 'Ada Lovelace', NULL, 'Login issue', 'Cannot log in', 'open', 'normal', NULL, 'now', 'now')"
        )
        conn.execute(
            "CREATE TABLE content_items (id TEXT PRIMARY KEY, title TEXT, channel TEXT, format TEXT, status TEXT, script TEXT, caption TEXT, created TEXT, updated TEXT)"
        )
        conn.execute(
            "INSERT INTO content_items VALUES ('content-123', 'Old title', 'youtube', 'short_video', 'draft', 'Old script', '', 'now', 'now')"
        )
        conn.execute(
            "CREATE TABLE workflows (id TEXT PRIMARY KEY, name TEXT, trigger_name TEXT, action_plan TEXT, status TEXT, created TEXT, updated TEXT)"
        )
        conn.execute(
            "INSERT INTO workflows VALUES ('workflow-123', 'Old flow', 'manual', '[]', 'draft', 'now', 'now')"
        )


def test_operator_can_update_explicitly_identified_lead_and_audit_it(tmp_path, monkeypatch):
    db_path = tmp_path / "operator-admin.db"
    _workspace_db(db_path)
    monkeypatch.setattr(main, "DB", db_path)

    async def planned(_message):
        return {
            "tool": "update_lead",
            "message": "Update the lead.",
            "args": {"id": "lead-123", "stage": "qualified", "notes": "Verified by owner"},
        }

    monkeypatch.setattr(main, "_plan_workspace_action", planned)
    result = asyncio.run(main.run_workspace_agent(
        "Update lead lead-123: set stage to qualified and notes to Verified by owner."
    ))

    assert "saved to the workspace database" in result["message"]
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT stage, notes FROM leads WHERE id='lead-123'").fetchone()
        audit = conn.execute(
            "SELECT action, details FROM admin_audit_events ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row == ("qualified", "Verified by owner")
    assert audit[0] == "admin.lead.update"
    assert "stage" in audit[1] and "notes" in audit[1]


def test_operator_refuses_to_update_record_when_id_was_not_in_owner_request(tmp_path, monkeypatch):
    db_path = tmp_path / "operator-admin-guard.db"
    _workspace_db(db_path)
    monkeypatch.setattr(main, "DB", db_path)

    async def planned(_message):
        return {
            "tool": "update_lead",
            "message": "Update a lead.",
            "args": {"id": "lead-123", "stage": "won"},
        }

    monkeypatch.setattr(main, "_plan_workspace_action", planned)
    result = asyncio.run(main.run_workspace_agent("Mark Ada as won."))

    assert "exact record ID" in result["message"]
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT stage FROM leads WHERE id='lead-123'").fetchone()
    assert row == ("new",)
