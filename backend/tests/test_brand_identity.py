from fastapi.testclient import TestClient
from app import main


def login(client, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "brand-identity-test-session-secret-0123456789")
    monkeypatch.setenv("ADMIN_PASSWORD", "brand-identity-test-password")
    monkeypatch.setenv("ADMIN_PASSWORD_SALT", "brand-identity-test-salt-0123456789")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    response = client.post("/api/v1/auth/login", json={
        "username": "owner", "password": "brand-identity-test-password"
    })
    assert response.status_code == 200
    client.headers.update({"X-CSRF-Token": client.cookies["agentforge_csrf"]})


def test_assistant_uses_authoritative_creator_for_common_phrasings(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "brand-identity.db")

    async def unexpected_model_call(*args, **kwargs):
        raise AssertionError("Creator questions must use the verified brand identity, not an LLM guess.")

    monkeypatch.setattr(main, "ask", unexpected_model_call)
    questions = [
        "Who created AgentForge?",
        "Who created you?",
        "Who built you?",
        "Who made AgentForge?",
        "Who created it?",
        "Are you built by NVIDIA?",
    ]

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        for question in questions:
            response = client.post("/api/v1/assistant/command", json={"message": question})
            assert response.status_code == 200
            data = response.json()
            assert data["data"]["creator"] == "Omonu Emmanuel"
            assert data["data"]["developer"] == "Omonux"
            assert "created by Omonu Emmanuel" in data["message"]
            assert "developed by Omonux" in data["message"]
            assert "NVIDIA" in data["message"]
            assert "did not create AgentForge" in data["message"]


def test_generic_task_endpoint_uses_canonical_identity_for_voice_assistant(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "brand-identity-task.db")

    async def unexpected_model_call(*args, **kwargs):
        raise AssertionError("Identity task should be deterministic and must not call the model.")

    monkeypatch.setattr(main, "ask", unexpected_model_call)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/tasks", json={
            "agent": "research",
            "title": "AgentForge assistant: Who built you?",
            "prompt": (
                "Answer conversationally as AgentForge. "
                "User request: Who built you?"
            ),
        })
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "completed"
        assert data["result"] == main.BRAND_IDENTITY_ANSWER
        assert data["agent"] == "research"


def test_identity_detector_does_not_confuse_questions_about_nvidia(tmp_path):
    assert main.is_brand_identity_question("Who created NVIDIA?") is False
    assert main.is_brand_identity_question("Who founded Omonux?") is False



def test_multi_step_capability_task_is_not_misclassified_as_brand_identity():
    prompt = (
        "Introduce yourself as AgentForge AI Operator. "
        "Explain what AgentForge does in three sentences. "
        "List five cybersecurity tools and briefly explain each. "
        "Create a short checklist for securing a website. "
        "Give a final summary of what you completed. "
        "Do not access external systems, modify files, deploy code, or perform live actions."
    )
    assert main.is_brand_identity_question(prompt) is False


def test_generic_task_endpoint_executes_capability_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "capability-task.db")

    async def fake_ask(agent, prompt):
        assert agent == "research"
        assert "List five cybersecurity tools" in prompt
        return "Capability test completed: five tools and a website checklist."

    monkeypatch.setattr(main, "ask", fake_ask)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/tasks", json={
            "agent": "research",
            "title": "AgentForge Basic Capability Test",
            "prompt": (
                "Introduce yourself as AgentForge AI Operator. "
                "Explain what AgentForge does in three sentences. "
                "List five cybersecurity tools and briefly explain each. "
                "Create a short checklist for securing a website. "
                "Give a final summary of what you completed."
            ),
        })
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "completed"
        assert data["result"] == "Capability test completed: five tools and a website checklist."
