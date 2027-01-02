import json

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import cyber_ai, cyber_store, cyberlab_schema, main


AUTH_ENV = {
    "SESSION_SECRET": "test-session-secret-that-is-long-enough-123456",
    "ADMIN_PASSWORD": "strong-test-password-12345",
    "ADMIN_PASSWORD_SALT": "test-salt-0123456789abcdef",
    "COOKIE_SECURE": "false",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "cyber-test.db"
    monkeypatch.setattr(main, "DB", db_path)
    monkeypatch.setattr(cyberlab_schema, "DB", db_path)
    cyberlab_schema._SCHEMA_READY = False
    cyber_store._READY_PATHS.clear()
    for key, value in AUTH_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("SECRET_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("CYBER_AI_BASE_URL", raising=False)
    monkeypatch.delenv("CYBER_AI_API_KEY", raising=False)
    monkeypatch.delenv("CYBER_AI_MODEL", raising=False)
    with TestClient(main.app) as test_client:
        response = test_client.post(
            "/api/v1/auth/login",
            json={"username": "owner", "password": AUTH_ENV["ADMIN_PASSWORD"]},
        )
        assert response.status_code == 200
        test_client.headers.update({"X-CSRF-Token": test_client.cookies["agentforge_csrf"]})
        yield test_client
    cyberlab_schema._SCHEMA_READY = False
    cyber_store._READY_PATHS.clear()


def test_cyber_routes_require_session_and_csrf(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "anon.db")
    monkeypatch.setattr(cyberlab_schema, "DB", tmp_path / "anon.db")
    cyberlab_schema._SCHEMA_READY = False
    cyber_store._READY_PATHS.clear()
    for key, value in AUTH_ENV.items():
        monkeypatch.setenv(key, value)
    with TestClient(main.app) as anonymous:
        assert anonymous.get("/api/v1/cyber/status").status_code == 401
        assert anonymous.post("/api/v1/cyber/chat", json={"message": "review this code"}).status_code == 401
        assert anonymous.get("/api/v1/cyber/tools").status_code == 401
    cyberlab_schema._SCHEMA_READY = False
    cyber_store._READY_PATHS.clear()


def test_csrf_is_required_for_state_changes(client):
    headers = dict(client.headers)
    client.headers.pop("X-CSRF-Token", None)
    response = client.post("/api/v1/cyber/chat", json={"message": "hello"})
    assert response.status_code == 403
    client.headers.update(headers)


def test_status_tools_and_labs(client):
    status = client.get("/api/v1/cyber/status")
    assert status.status_code == 200
    payload = status.json()
    assert payload["department"] == "OMONUX CYBER"
    assert payload["safety"]["active_target_scanning_from_chat"] is False
    assert payload["provider"]["configured"] is False
    assert payload["tools"]["total"] == 24

    tools = client.get("/api/v1/cyber/tools").json()
    assert tools["total"] == 24
    assert tools["source"].startswith("existing CyberLab")
    assert any(tool["slug"] == "http-security-headers" for tool in tools["tools"])
    assert all("availability" in tool for tool in tools["tools"])

    labs = client.get("/api/v1/cyber/labs").json()
    assert len(labs["labs"]) >= 8
    assert labs["safety_policy"]


def test_code_review_chat_creates_task_report_and_redacts_evidence(client):
    secret = "sk-live-verysecretvalue123456"
    message = (
        "Review this code for security issues:\n"
        "```python\n"
        "def run(user_input):\n"
        "    eval(user_input)\n"
        f"    api_key = \"{secret}\"\n"
        "```"
    )
    response = client.post("/api/v1/cyber/chat", json={"message": message})
    assert response.status_code == 200
    data = response.json()
    assert data["intent"] == "code_review"
    assert data["severity"] in ("high", "critical")
    assert data["task_id"] and data["report_id"]
    assert data["provider_used"] == "deterministic local engine"
    assert "hardcoded" in data["message"].lower() or "credential" in data["message"].lower()

    report = client.get(f"/api/v1/cyber/reports/{data['report_id']}").json()["report"]
    assert report["task_id"] == data["task_id"]
    assert "Static source-code security review" in report["body"]
    assert secret not in report["body"]
    assert secret not in json.dumps(report)

    task = client.get(f"/api/v1/cyber/tasks/{data['task_id']}").json()
    assert task["task"]["status"] == "completed"
    assert task["steps"]
    assert task["report"]["id"] == data["report_id"]
    assert secret not in json.dumps(task["task"]["result"])

    conversation = client.get(f"/api/v1/cyber/conversations/{data['conversation_id']}").json()
    assert len(conversation["messages"]) == 2
    assert conversation["messages"][0]["role"] == "user"
    assert conversation["messages"][1]["role"] == "assistant"
    assert conversation["tasks"]

    executions = client.get("/api/v1/cyber/executions").json()["executions"]
    assert executions and executions[0]["tool"] == "static-code-review"


def test_structured_task_endpoints_cover_config_deps_incident_and_lab(client):
    config = client.post(
        "/api/v1/cyber/tasks",
        json={"objective": "Review this configuration:\nCOOKIE_SECURE=false\nDEBUG=true\nCORS_ORIGINS=*"},
    )
    assert config.status_code == 200
    assert config.json()["task"]["intent"] == "config_review"
    assert config.json()["task"]["severity"] in ("high", "critical")

    deps = client.post(
        "/api/v1/cyber/tasks",
        json={"objective": "Check this requirements.txt:\nfastapi>=0.115\nrequests\n"},
    )
    assert deps.status_code == 200
    assert deps.json()["task"]["intent"] == "dependency_analysis"
    assert deps.json()["task"]["result"]["findings"]

    incident = client.post(
        "/api/v1/cyber/tasks",
        json={"objective": "Help triage this incident log:\n2026-01-01T10:00:00Z failed login for admin from 203.0.113.10\n2026-01-01T10:00:05Z denied access\n2026-01-01T10:00:10Z failed login again"},
    )
    assert incident.status_code == 200
    assert incident.json()["task"]["intent"] == "incident_support"
    assert "203.0.113.10" in incident.json()["task"]["result"]["details"]["ips"]

    lab = client.post("/api/v1/cyber/tasks", json={"objective": "Give me a beginner IDOR lab exercise using OWASP Juice Shop"})
    assert lab.status_code == 200
    assert lab.json()["task"]["intent"] == "lab_training"
    assert lab.json()["report"]["body"].count("## Lab exercises") == 1

    bad_intent = client.post("/api/v1/cyber/tasks", json={"objective": "x", "intent": "not_a_real_intent"})
    assert bad_intent.status_code == 400


def test_general_chat_uses_fallback_without_provider(client):
    response = client.post("/api/v1/cyber/chat", json={"message": "Hello, what can you do?"})
    assert response.status_code == 200
    data = response.json()
    assert data["intent"] == "general_question"
    assert data["task_id"] is None
    assert "OMONUX CYBER" in data["message"]
    assert "code" in data["message"].lower()


def test_provider_crud_encrypts_key_and_never_returns_it(client, monkeypatch):
    # Saving a key without SECRET_ENCRYPTION_KEY is refused instead of storing plaintext.
    missing_key = client.post(
        "/api/v1/cyber/providers",
        json={"name": "Test", "base_url": "https://api.example.test/v1", "model": "test-model", "api_key": "sk-test-secret-123456"},
    )
    assert missing_key.status_code == 503

    monkeypatch.setenv("SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    created = client.post(
        "/api/v1/cyber/providers",
        json={"name": "Test Provider", "base_url": "https://api.example.test/v1", "model": "test-model", "api_key": "sk-test-secret-123456", "activate": True},
    )
    assert created.status_code == 200
    provider = created.json()["provider"]
    assert provider["has_api_key"] is True
    assert "sk-test-secret-123456" not in created.text
    provider_id = provider["id"]

    listing = client.get("/api/v1/cyber/providers")
    assert listing.status_code == 200
    assert "sk-test-secret-123456" not in listing.text
    listed = listing.json()
    assert listed["configured"] is True
    assert any(item["id"] == provider_id and item["is_active"] for item in listed["providers"])

    # Server-side storage is encrypted, not plaintext.
    stored = cyber_store.get_provider(provider_id, include_secret=True)
    assert stored["api_key"] == "sk-test-secret-123456"
    with cyber_store._db() as conn:
        row = conn.execute("SELECT api_key_cipher FROM cyber_providers WHERE id=?", (provider_id,)).fetchone()
    assert row["api_key_cipher"] and "sk-test-secret" not in row["api_key_cipher"]

    updated = client.patch(f"/api/v1/cyber/providers/{provider_id}", json={"model": "test-model-2", "timeout_seconds": 60})
    assert updated.status_code == 200
    assert updated.json()["provider"]["model"] == "test-model-2"
    assert updated.json()["provider"]["has_api_key"] is True
    assert "sk-test-secret-123456" not in updated.text

    # URL validation blocks unsupported schemes and cloud metadata endpoints.
    assert client.post("/api/v1/cyber/providers", json={"name": "Bad", "base_url": "file:///etc/passwd", "model": "x"}).status_code == 400
    assert client.post("/api/v1/cyber/providers", json={"name": "Bad", "base_url": "http://169.254.169.254/latest", "model": "x"}).status_code == 400

    settings = client.put("/api/v1/cyber/settings", json={"memory_window": 30, "temperature": 0.3, "active_provider_id": provider_id})
    assert settings.status_code == 200
    assert settings.json()["settings"]["memory_window"] == 30

    deleted = client.delete(f"/api/v1/cyber/providers/{provider_id}")
    assert deleted.status_code == 200
    assert all(item["id"] != provider_id for item in client.get("/api/v1/cyber/providers").json()["providers"])


def test_provider_connection_test_uses_chat_layer(client, monkeypatch):
    monkeypatch.setenv("CYBER_AI_BASE_URL", "https://ai.example.test/v1")
    monkeypatch.setenv("CYBER_AI_API_KEY", "test-key")
    monkeypatch.setenv("CYBER_AI_MODEL", "example-model")

    async def fake_completion(provider, messages, **kwargs):
        assert provider.model == "example-model"
        return "OMONUX CYBER online", {"provider": provider.safe_name, "model": provider.model}

    monkeypatch.setattr(cyber_ai, "chat_completion", fake_completion)
    response = client.post("/api/v1/cyber/providers/env/test", json={})
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert "online" in payload["reply"].lower()
    assert "test-key" not in response.text


def test_model_assisted_planning_and_synthesis(client, monkeypatch):
    monkeypatch.setenv("CYBER_AI_BASE_URL", "https://ai.example.test/v1")
    monkeypatch.setenv("CYBER_AI_API_KEY", "test-key")
    monkeypatch.setenv("CYBER_AI_MODEL", "example-model")
    calls = []

    async def fake_completion(provider, messages, **kwargs):
        calls.append(messages[0]["content"])
        if "planning layer" in messages[0]["content"]:
            return json.dumps({
                "title": "Model-reviewed source security assessment",
                "summary": "Planned defensive source review",
                "approach": "Inspect supplied code and explain remediation.",
                "steps": [{"title": "Review code patterns", "tool": "static-code-review", "detail": "local only"}],
                "tools": ["static-code-review"],
                "cautions": ["do not scan external targets"],
            }), {"provider": provider.safe_name}
        return "Model narrative: the eval call is dangerous; remove it.", {"provider": provider.safe_name}

    monkeypatch.setattr(cyber_ai, "chat_completion", fake_completion)
    response = client.post("/api/v1/cyber/chat", json={"message": "Review this code:\n```python\neval(user_input)\n```"})
    assert response.status_code == 200
    data = response.json()
    assert data["intent"] == "code_review"
    assert "Environment provider" in data["provider_used"]
    assert "Model narrative" in data["message"]
    assert len(calls) == 2

    task = client.get(f"/api/v1/cyber/tasks/{data['task_id']}").json()["task"]
    assert task["provider"].startswith("Environment provider")
    assert task["plan"]["source"].startswith("model-assisted")
    assert task["result"]["ai_analysis"].startswith("Model narrative")

    report = client.get(f"/api/v1/cyber/reports/{data['report_id']}").json()["report"]
    assert "Model-assisted analysis" in report["body"]
    assert "test-key" not in json.dumps(data)


def test_conversation_lifecycle(client):
    created = client.post("/api/v1/cyber/chat", json={"message": "Design a security monitoring plan for my API"}).json()
    cid = created["conversation_id"]
    conversations = client.get("/api/v1/cyber/conversations").json()["conversations"]
    assert any(item["id"] == cid for item in conversations)
    detail = client.get(f"/api/v1/cyber/conversations/{cid}").json()
    assert detail["conversation"]["id"] == cid
    assert len(detail["messages"]) == 2
    tasks = client.get("/api/v1/cyber/tasks", params={"conversation_id": cid}).json()["tasks"]
    assert len(tasks) == 1
    reports = client.get("/api/v1/cyber/reports", params={"conversation_id": cid}).json()["reports"]
    assert len(reports) == 1
    assert client.delete(f"/api/v1/cyber/conversations/{cid}").status_code == 200
    assert client.get(f"/api/v1/cyber/conversations/{cid}").status_code == 404


def test_target_registration_requires_authorization_evidence(client):
    created = client.post(
        "/api/v1/cyber/targets",
        json={"label": "Lab app", "target": "localhost.localdomain", "target_type": "host", "scope_notes": "Isolated lab only"},
    )
    # localhost-like hostnames may be rejected by the target validator; use a normal domain fallback.
    if created.status_code != 200:
        created = client.post(
            "/api/v1/cyber/targets",
            json={"label": "Lab app", "target": "lab.example.com", "target_type": "domain", "scope_notes": "Isolated lab only"},
        )
    assert created.status_code == 200, created.text
    target = created.json()["target"]
    assert target["authorization"] == "unverified"
    target_id = target["id"]

    denied = client.post(f"/api/v1/cyber/targets/{target_id}/authorize", json={"evidence": ""})
    assert denied.status_code == 422

    authorized = client.post(
        f"/api/v1/cyber/targets/{target_id}/authorize",
        json={"evidence": "Signed engagement letter #2026-01 for lab.example.com"},
    )
    assert authorized.status_code == 200
    assert authorized.json()["target"]["effective_authorization"] == "authorized"

    revoked = client.post(f"/api/v1/cyber/targets/{target_id}/revoke", json={"reason": "Engagement complete"})
    assert revoked.status_code == 200
    assert revoked.json()["target"]["effective_authorization"] == "revoked"

    listed = client.get("/api/v1/cyber/targets").json()
    assert listed["scope"]["total"] >= 1
    assert client.delete(f"/api/v1/cyber/targets/{target_id}").status_code == 200
