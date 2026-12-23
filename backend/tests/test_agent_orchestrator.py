import asyncio
import time

from fastapi import HTTPException
from fastapi.testclient import TestClient
from app import main, agent_orchestrator


def login(client, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "agent-orchestration-session-secret-0123456789")
    monkeypatch.setenv("ADMIN_PASSWORD", "agent-orchestration-test-password")
    monkeypatch.setenv("ADMIN_PASSWORD_SALT", "agent-orchestration-salt-0123456789")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    response = client.post("/api/v1/auth/login", json={
        "username": "owner", "password": "agent-orchestration-test-password"
    })
    assert response.status_code == 200
    client.headers.update({"X-CSRF-Token": client.cookies["agentforge_csrf"]})


def test_multi_agent_request_creates_and_executes_five_dependent_tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-orchestration.db")
    calls = []

    async def fake_ask(agent, prompt):
        calls.append((agent, prompt))
        return f"Verified internal draft result from {agent}."

    monkeypatch.setattr(main, "ask", fake_ask)

    objective = (
        "Act as the central AgentForge orchestrator. I want to launch AgentForge as a "
        "business SaaS platform. Create a coordinated project plan using all five configured "
        "specialist agents: Research should investigate Nigerian and international AI automation "
        "markets, competitors, pricing and demand; Sales should design customer acquisition; "
        "Content should prepare a 30-day marketing plan; Support should design onboarding; "
        "Automation should connect the departments. Save every task and report dependencies."
    )

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={"message": objective})
        assert response.status_code == 200
        payload = response.json()
        data = payload["data"]
        assert data["task_count"] == 5
        assert data["orchestration_id"]
        assert len({task["id"] for task in data["tasks"]}) == 5
        assert {task["agent"] for task in data["tasks"]} == {
            "research", "sales", "content", "support", "automation"
        }

        tasks_by_agent = {task["agent"]: task for task in data["tasks"]}
        assert tasks_by_agent["research"]["dependencies"] == []
        assert tasks_by_agent["sales"]["dependencies"] == ["research"]
        assert tasks_by_agent["content"]["dependencies"] == ["research", "sales"]
        assert tasks_by_agent["support"]["dependencies"] == ["research", "sales"]
        assert tasks_by_agent["automation"]["dependencies"] == [
            "research", "sales", "content", "support"
        ]

        deadline = time.monotonic() + 8
        detail = None
        while time.monotonic() < deadline:
            detail_response = client.get(
                f"/api/v1/orchestrations/{data['orchestration_id']}"
            )
            assert detail_response.status_code == 200
            detail = detail_response.json()
            if detail["status"] in ("completed", "partial", "failed"):
                break
            time.sleep(0.05)

        assert detail["status"] == "completed"
        assert all(task["status"] == "completed" for task in detail["tasks"])
        assert {agent for agent, _ in calls} == {
            "research", "sales", "content", "support", "automation"
        }
        for _, prompt in calls:
            assert objective in prompt
        assert all(task["result"].startswith("Verified internal draft result") for task in detail["tasks"])

        saved_tasks = client.get("/api/v1/tasks").json()
        saved_ids = {task["id"] for task in saved_tasks}
        assert {task["id"] for task in detail["tasks"]} <= saved_ids
        assert client.get("/api/v1/orchestrations").status_code == 200
        progress = client.post("/api/v1/assistant/command", json={
            "message": "Show me the latest orchestration progress."
        })
        assert progress.status_code == 200
        assert progress.json()["data"]["orchestrations"][0]["id"] == data["orchestration_id"]
        assert "research:" in progress.json()["message"]


def test_workspace_status_question_does_not_create_orchestration_or_web_search(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-status.db")

    async def unexpected_ask(*args, **kwargs):
        raise AssertionError("A simple status request should not invoke the model planner.")

    async def unexpected_web_research(*args, **kwargs):
        raise AssertionError("A workspace status request must read internal records, not public-web search.")

    monkeypatch.setattr(main, "ask", unexpected_ask)
    monkeypatch.setattr(main, "run_web_research", unexpected_web_research)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "What is the current AgentForge workspace status?"
        })
        assert response.status_code == 200
        assert "workspace is available" in response.json()["message"].lower()
        assert client.get("/api/v1/orchestrations").json() == []


def test_failed_prerequisite_blocks_dependent_specialists(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-orchestration-failure.db")
    calls = []

    async def failing_research(agent, prompt):
        calls.append(agent)
        if agent == "research":
            raise RuntimeError("provider unavailable")
        return f"Unexpected dependent result from {agent}."

    monkeypatch.setattr(main, "ask", failing_research)
    objective = (
        "Act as the central AgentForge orchestrator. Create a coordinated project plan "
        "using all five configured specialist agents: research, sales, content, support "
        "and automation. Save all five tasks and coordinate their dependencies."
    )
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        created = client.post("/api/v1/assistant/command", json={"message": objective}).json()
        orchestration_id = created["data"]["orchestration_id"]

        deadline = time.monotonic() + 8
        detail = None
        while time.monotonic() < deadline:
            detail = client.get(f"/api/v1/orchestrations/{orchestration_id}").json()
            if detail["status"] in ("completed", "partial", "failed"):
                break
            time.sleep(0.05)

        assert detail["status"] == "failed"
        states = {item["agent"]: item["status"] for item in detail["tasks"]}
        assert states["research"] == "failed"
        assert all(states[name] == "blocked" for name in ("sales", "content", "support", "automation"))
        assert calls == ["research"]


def test_create_request_with_status_reporting_words_is_not_misrouted(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-orchestration-route-priority.db")

    async def fake_ask(agent, prompt):
        return f"Prepared internal draft for {agent}."

    monkeypatch.setattr(main, "ask", fake_ask)

    # This mirrors the acceptance prompt sent through the deployed voice assistant.
    objective = (
        "Act as the central AgentForge orchestrator. "
        "I want to launch AgentForge as a business SaaS platform.\n\n"
        "Create five specialist tasks:\n"
        "1. Research: Investigate the Nigerian and international AI automation market.\n"
        "2. Sales: Develop a B2B customer acquisition strategy.\n"
        "3. Content: Create a 30-day marketing plan.\n"
        "4. Support: Design customer onboarding and support.\n"
        "5. Automation: Connect the departments through internal workflows.\n\n"
        "Save all five tasks, execute their AI assignments in dependency order, and report:\n"
        "- Each task ID\n"
        "- Assigned specialist\n"
        "- Dependencies\n"
        "- Current status\n"
        "- Completed results\n"
        "- Failed or blocked tasks\n\n"
        "Preserve the full objective. Do not invent research or claim external actions. "
        "Do not publish, spend money, send messages or place trades."
    )

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={"message": objective})
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["task_count"] == 5
        assert data["orchestration_id"]
        assert {task["agent"] for task in data["tasks"]} == {
            "research", "sales", "content", "support", "automation"
        }



def test_concurrent_orchestration_dispatch_claims_work_once(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-orchestration-claim.db")
    with main.db() as conn:
        conn.execute(
            "CREATE TABLE tasks(id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT, "
            "status TEXT, result TEXT, error TEXT, created TEXT)"
        )

    calls = []

    async def fake_ask(agent, prompt):
        calls.append(agent)
        await asyncio.sleep(0.02)
        return f"Completed by {agent}."

    orchestration = agent_orchestrator.create_orchestration(
        "Coordinate all five specialist agents for an internal test.",
        main.db,
        main.stamp,
        main.AGENTS.keys(),
    )

    async def run_both_dispatch_paths():
        await asyncio.gather(
            agent_orchestrator.process_orchestration(
                orchestration["id"], main.db, fake_ask, main.stamp
            ),
            agent_orchestrator.process_orchestration(
                orchestration["id"], main.db, fake_ask, main.stamp
            ),
        )

    asyncio.run(run_both_dispatch_paths())
    final = agent_orchestrator.get_orchestration(orchestration["id"], main.db)
    assert final["status"] == "completed"
    assert len(calls) == 5
    assert set(calls) == {"research", "sales", "content", "support", "automation"}
    assert all(task["status"] == "completed" for task in final["tasks"])



def test_transient_provider_failure_retries_with_bounded_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-orchestration-retry.db")
    with main.db() as conn:
        conn.execute(
            "CREATE TABLE tasks(id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT, "
            "status TEXT, result TEXT, error TEXT, created TEXT)"
        )

    calls = []

    async def flaky_ask(agent, prompt):
        calls.append(agent)
        if len(calls) < 3:
            raise TimeoutError("temporary provider timeout")
        return "Recovered successfully."

    orchestration = agent_orchestrator.create_orchestration(
        "Retry a temporary provider failure safely.",
        main.db,
        main.stamp,
        ["research", "sales"],
    )
    result = asyncio.run(agent_orchestrator.process_orchestration(
        orchestration["id"], main.db, flaky_ask, main.stamp
    ))
    research = next(task for task in result["tasks"] if task["agent"] == "research")
    assert research["status"] == "completed"
    assert research["attempt_count"] == 3
    assert research["max_attempts"] == 3
    assert research["result"] == "Recovered successfully."
    assert research["finished_at"]
    assert calls.count("research") == 3


def test_permanent_provider_error_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-orchestration-no-retry.db")
    with main.db() as conn:
        conn.execute(
            "CREATE TABLE tasks(id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT, "
            "status TEXT, result TEXT, error TEXT, created TEXT)"
        )

    calls = []

    async def invalid_request(agent, prompt):
        calls.append(agent)
        raise ValueError("invalid specialist input")

    orchestration = agent_orchestrator.create_orchestration(
        "Do not retry permanent invalid input.",
        main.db,
        main.stamp,
        ["research", "sales"],
    )
    result = asyncio.run(agent_orchestrator.process_orchestration(
        orchestration["id"], main.db, invalid_request, main.stamp
    ))
    research = next(task for task in result["tasks"] if task["agent"] == "research")
    assert research["status"] == "failed"
    assert research["attempt_count"] == 1
    assert "after 1 attempt" in research["error"]
    assert calls == ["research"]


def test_engineering_objective_selects_engineering_specialists_not_business_roles(tmp_path):
    db_path = tmp_path / "engineering-orchestration.db"

    def db():
        import sqlite3
        class Connection:
            def __enter__(self):
                self.conn = sqlite3.connect(db_path)
                self.conn.row_factory = sqlite3.Row
                return self.conn
            def __exit__(self, *args):
                self.conn.commit()
                self.conn.close()
        return Connection()

    with db() as conn:
        conn.execute(
            "CREATE TABLE tasks(id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT, "
            "status TEXT, result TEXT, error TEXT, created TEXT)"
        )
    objective = (
        "Orchestrate a full AgentForge software engineering improvement: fix backend APIs, "
        "frontend scrolling and navigation, strengthen application security, improve Neon "
        "database reliability, and run regression tests plus Render deployment checks."
    )
    plan = agent_orchestrator.create_orchestration(
        objective, db, lambda: "2026-12-23T00:00:00Z",
        ["research", "sales", "content", "support", "automation",
         "backend", "frontend", "security", "database", "qa"]
    )
    roles = {task["agent"] for task in plan["tasks"]}
    assert roles == {"backend", "frontend", "security", "database", "qa"}
    assert all("engineering" in task["title"].lower() for task in plan["tasks"])


def test_business_objective_keeps_business_specialists(tmp_path):
    db_path = tmp_path / "business-orchestration.db"

    def db():
        import sqlite3
        class Connection:
            def __enter__(self):
                self.conn = sqlite3.connect(db_path)
                self.conn.row_factory = sqlite3.Row
                return self.conn
            def __exit__(self, *args):
                self.conn.commit()
                self.conn.close()
        return Connection()

    with db() as conn:
        conn.execute(
            "CREATE TABLE tasks(id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT, "
            "status TEXT, result TEXT, error TEXT, created TEXT)"
        )
    objective = (
        "Coordinate a business launch with market research, customer acquisition, "
        "a marketing content calendar, customer onboarding and workflow automation."
    )
    plan = agent_orchestrator.create_orchestration(
        objective, db, lambda: "2026-12-23T00:00:00Z",
        ["research", "sales", "content", "support", "automation",
         "backend", "frontend", "security", "database", "qa"]
    )
    roles = {task["agent"] for task in plan["tasks"]}
    assert roles == {"research", "sales", "content", "support", "automation"}


def test_dependency_context_uses_real_newlines(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agent-orchestration-context.db")
    with main.db() as conn:
        conn.execute(
            "CREATE TABLE tasks(id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT, "
            "status TEXT, result TEXT, error TEXT, created TEXT, "
            "attempt_count INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3, "
            "started_at TEXT, finished_at TEXT)"
        )

    captured = {}

    async def capture_prompt(agent, prompt):
        captured["prompt"] = prompt
        return "Downstream result."

    task = {
        "id": "context-test-task",
        "agent": "frontend",
        "prompt": "Implement the frontend using the verified backend contract.",
        "max_attempts": 1,
    }
    result = asyncio.run(agent_orchestrator._execute_ready_task(
        task,
        {"backend": "Verified backend API contract."},
        main.db,
        capture_prompt,
        main.stamp,
    ))

    assert result == "completed"
    prompt = captured["prompt"]
    assert "\\n" not in prompt
    assert "\n\nVerified internal outputs" in prompt
    assert "\n--- Backend output ---\nVerified backend API contract.\n" in prompt



def test_provider_auth_failure_is_not_retried():
    error = HTTPException(
        status_code=502,
        detail="Primary AI (api.example.test): provider rejected the API key (401).",
    )
    assert agent_orchestrator._is_retryable_error(error) is False


def test_provider_temporary_failure_is_retryable():
    error = HTTPException(
        status_code=502,
        detail="Primary AI: request timed out or the provider could not be reached.",
    )
    assert agent_orchestrator._is_retryable_error(error) is True


def test_provider_http_status_without_detail_is_still_classified():
    assert agent_orchestrator._is_retryable_error(HTTPException(status_code=401)) is False
    assert agent_orchestrator._is_retryable_error(HTTPException(status_code=503)) is True


def test_provider_failure_log_detail_is_redacted():
    error = HTTPException(
        status_code=502,
        detail="Provider rejected api_key=private-value",
    )
    safe = agent_orchestrator._safe_exception_detail(error)
    assert safe == "Provider rejected api_key=[redacted]"


def test_provider_error_detail_is_safe_for_task_history():
    error = HTTPException(
        status_code=502,
        detail="Provider failed with api_key=private-value and Bearer private-token",
    )
    safe = agent_orchestrator._safe_exception_detail(error)
    assert safe is not None
    assert "private-value" not in safe
    assert "private-token" not in safe
    assert "[redacted]" in safe



def test_recover_interrupted_tasks_without_leaving_ghost_running_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "interrupted-task-recovery.db")
    with main.db() as conn:
        conn.execute(
            "CREATE TABLE tasks(id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT, "
            "status TEXT, result TEXT, error TEXT, created TEXT)"
        )
        conn.execute(
            "INSERT INTO tasks(id,agent,title,prompt,status,created) VALUES(?,?,?,?,?,?)",
            ("standalone", "research", "Interrupted request", "Research this", "running", "before-restart"),
        )
        conn.execute(
            "INSERT INTO tasks(id,agent,title,prompt,status,created) VALUES(?,?,?,?,?,?)",
            ("linked", "backend", "Interrupted specialist", "Fix this", "running", "before-restart"),
        )
        conn.execute(
            "INSERT INTO tasks(id,agent,title,prompt,status,created) VALUES(?,?,?,?,?,?)",
            ("waiting", "qa", "Queued request", "Check this", "queued", "before-restart"),
        )
        conn.execute(
            "CREATE TABLE orchestrations(id TEXT PRIMARY KEY, title TEXT NOT NULL, objective TEXT NOT NULL, "
            "status TEXT NOT NULL, error TEXT, created TEXT NOT NULL, updated TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO orchestrations(id,title,objective,status,created,updated) "
            "VALUES('orchestration-1','Recovery test','Test restart recovery','running','before','before')"
        )
        conn.execute(
            "CREATE TABLE orchestration_task_links(orchestration_id TEXT NOT NULL, task_id TEXT NOT NULL UNIQUE, "
            "agent TEXT NOT NULL, dependencies TEXT NOT NULL, sequence INTEGER NOT NULL, "
            "PRIMARY KEY(orchestration_id, task_id))"
        )
        conn.execute(
            "INSERT INTO orchestration_task_links VALUES('orchestration-1','linked','backend','[]',0)"
        )

    agent_orchestrator.recover_interrupted_orchestrations(main.db, lambda: "restart-stamp")

    with main.db() as conn:
        standalone = conn.execute(
            "SELECT status,error,finished_at FROM tasks WHERE id='standalone'"
        ).fetchone()
        linked = conn.execute("SELECT status FROM tasks WHERE id='linked'").fetchone()
        waiting = conn.execute("SELECT status FROM tasks WHERE id='waiting'").fetchone()
        orchestration = conn.execute(
            "SELECT status,updated FROM orchestrations WHERE id='orchestration-1'"
        ).fetchone()

    assert standalone["status"] == "failed"
    assert "interrupted by a service restart" in standalone["error"]
    assert standalone["finished_at"] == "restart-stamp"
    assert linked["status"] == "queued"
    assert waiting["status"] == "queued"
    assert orchestration["status"] == "queued"
    assert orchestration["updated"] == "restart-stamp"


def test_provider_auth_http_errors_are_not_retried():
    from fastapi import HTTPException
    from app.agent_orchestrator import _is_retryable_error

    assert not _is_retryable_error(HTTPException(401, "provider rejected the API key (401)"))
    assert not _is_retryable_error(HTTPException(403, "provider denied access (403)"))
    assert not _is_retryable_error(HTTPException(404, "provider model or endpoint was not found (404)"))
    assert not _is_retryable_error(HTTPException(502, "Primary provider failed (provider rejected the API key); backup also failed"))


def test_transient_provider_http_errors_are_retryable():
    from fastapi import HTTPException
    from app.agent_orchestrator import _is_retryable_error

    assert _is_retryable_error(HTTPException(408, "provider request timed out"))
    assert _is_retryable_error(HTTPException(429, "provider rate limit reached"))
    assert _is_retryable_error(HTTPException(502, "upstream gateway temporarily unavailable"))
    assert _is_retryable_error(HTTPException(503, "upstream temporarily unavailable"))


def test_provider_error_detail_is_preserved_and_redacted():
    from fastapi import HTTPException
    from app.agent_orchestrator import _safe_exception_detail

    detail = _safe_exception_detail(HTTPException(
        401, "provider rejected key=sk-example-secret and Bearer abc.def.ghi"
    ))
    assert detail is not None
    assert "provider rejected" in detail
    assert "sk-example-secret" not in detail
    assert "abc.def.ghi" not in detail


def test_non_string_http_detail_is_serialized_safely():
    from fastapi import HTTPException
    from app.agent_orchestrator import _safe_exception_detail

    detail = _safe_exception_detail(HTTPException(502, {"error": "upstream unavailable"}))
    assert detail == '{"error": "upstream unavailable"}'
