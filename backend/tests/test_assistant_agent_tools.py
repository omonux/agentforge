from fastapi.testclient import TestClient
from app import main


def login(client, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "agent-test-session-secret-0123456789abcdef")
    monkeypatch.setenv("ADMIN_PASSWORD", "agent-test-password-12345")
    monkeypatch.setenv("ADMIN_PASSWORD_SALT", "agent-test-salt-0123456789abcdef")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    response = client.post("/api/v1/auth/login", json={
        "username": "owner", "password": "agent-test-password-12345"
    })
    assert response.status_code == 200
    client.headers.update({"X-CSRF-Token": client.cookies["agentforge_csrf"]})


def test_assistant_executes_allowlisted_content_draft(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-content.db")

    async def plan(*args, **kwargs):
        return '{"tool":"create_content_draft","message":"","args":{"title":"AgentForge launch","channel":"tiktok","format":"short_video","script":"Show the dashboard, then invite viewers to explore AgentForge.","caption":"Meet AgentForge."}}'

    monkeypatch.setattr(main, "ask", plan)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Create a TikTok draft about AgentForge."
        })
        assert response.status_code == 200
        assert "saved as a draft" in response.json()["message"]
        records = client.get("/api/v1/content").json()
        assert len(records) == 1
        assert records[0]["title"] == "AgentForge launch"
        assert records[0]["status"] == "draft"
        assert records[0]["channel"] == "tiktok"


def test_assistant_rejects_unregistered_shell_action(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-no-shell.db")

    async def plan(*args, **kwargs):
        return '{"tool":"run_shell_command","message":"Command completed","args":{"command":"rm -rf /"}}'

    monkeypatch.setattr(main, "ask", plan)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Run a command on the server."
        })
        assert response.status_code == 200
        assert "verified AgentForge tool" in response.json()["message"]
        assert client.get("/api/v1/content").json() == []


def test_assistant_will_not_invent_crm_contact_name(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-no-invented-lead.db")

    async def plan(*args, **kwargs):
        return '{"tool":"create_lead","message":"","args":{"name":"Invented Person","email":"person@example.com","stage":"new"}}'

    monkeypatch.setattr(main, "ask", plan)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Add a lead from my notes."
        })
        assert response.status_code == 200
        assert "include the lead’s name" in response.json()["message"]
        assert client.get("/api/v1/crm/leads").json() == []
