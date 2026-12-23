from fastapi.testclient import TestClient
from app import main


def _login(client, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "admin-test-session-secret-long-enough-123456")
    monkeypatch.setenv("ADMIN_PASSWORD", "admin-test-password-123456")
    monkeypatch.setenv("ADMIN_PASSWORD_SALT", "admin-test-salt-0123456789abcdef")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    response = client.post("/api/v1/auth/login", json={
        "username": "owner", "password": "admin-test-password-123456"
    })
    assert response.status_code == 200
    client.headers.update({"X-CSRF-Token": client.cookies["agentforge_csrf"]})


def test_admin_routes_require_owner_session(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "owner-admin.db")
    monkeypatch.setenv("SESSION_SECRET", "admin-test-session-secret-long-enough-123456")
    monkeypatch.setenv("ADMIN_PASSWORD", "admin-test-password-123456")
    monkeypatch.setenv("ADMIN_PASSWORD_SALT", "admin-test-salt-0123456789abcdef")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    with TestClient(main.app) as client:
        denied = client.get("/api/v1/admin/overview")
        assert denied.status_code == 401
        _login(client, monkeypatch)
        response = client.get("/api/v1/admin/overview")
        assert response.status_code == 200
        data = response.json()
        assert data["authority"] == "authenticated_owner_session"
        assert data["mode"] == "owner_admin_with_audited_record_updates"
        assert data["capabilities"]["secret_readback"] is False
        assert data["capabilities"]["live_financial_execution"] is False
        assert client.get("/api/v1/admin/audit").status_code == 200

        assistant = client.post("/api/v1/assistant/command", json={
            "message": "Show the admin overview and list integrations"
        })
        assert assistant.status_code == 200
        assert assistant.json()["kind"] == "result"
        assert assistant.json()["data"]["authority"] == "authenticated_owner_session"
        assert assistant.json()["data"]["capabilities"]["secret_readback"] is False
