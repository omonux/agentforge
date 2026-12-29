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


def test_chat_uses_persistent_context_without_creating_a_task(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-chat.db")
    monkeypatch.setattr(
        main, "ai_provider_pair",
        lambda: (main.AIProvider("Test", "https://provider.example/v1", "test-key", "test-model"), None),
    )
    calls = []

    async def fake_complete(primary, backup, messages, temperature=0.3, timeout=90):
        calls.append(messages)
        return ("Your name is Omonu Emmanuel." if len(calls) == 1 else "Yes, I remember. We are building AgentForge."), "Test provider"

    monkeypatch.setattr(main, "complete_with_failover", fake_complete)

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        first = client.post("/api/v1/assistant/chat", json={"message": "What is my name?"})
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["conversation_id"]
        assert "Omonu Emmanuel" in calls[0][0]["content"]
        assert len(main.tasks()) == 0

        second = client.post("/api/v1/assistant/chat", json={
            "message": "What are we building?",
            "conversation_id": first_body["conversation_id"],
        })
        assert second.status_code == 200
        assert second.json()["message"] == "Yes, I remember. We are building AgentForge."
        assert any(item["role"] == "user" and item["content"] == "What is my name?" for item in calls[1])
        assert any(item["role"] == "assistant" and item["content"] == "Your name is Omonu Emmanuel." for item in calls[1])
        assert len(main.tasks()) == 0


def test_chat_rejects_invalid_conversation_id(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-chat-invalid.db")
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/chat", json={
            "message": "Hello", "conversation_id": "not-a-uuid"
        })
        assert response.status_code == 400


def test_feedback_is_saved_for_review_not_automatic_training(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-feedback.db")
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        chat = client.post("/api/v1/assistant/chat", json={"message": "Hello"})
        assert chat.status_code == 502  # No provider is configured in this isolated test.
        # Feedback is accepted only with a valid conversation identifier.
        response = client.post("/api/v1/assistant/feedback", json={
            "conversation_id": "7e8a7f31-4e18-49c9-bc93-41a3e06b4df2",
            "rating": 2,
            "correction": "Please keep spoken answers shorter.",
        })
        assert response.status_code == 200
        assert response.json()["status"] == "candidate_for_review"
        assert response.json()["automatic_training"] is False
