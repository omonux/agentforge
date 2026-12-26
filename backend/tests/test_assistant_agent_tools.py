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



def test_long_operator_execution_prompt_is_not_misclassified_as_workspace_status(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-long-operator-prompt.db")
    called = {"value": False}

    async def route_specific_request(message):
        called["value"] = True
        return {"kind": "result", "message": "Routed to the specific execution handler."}

    monkeypatch.setattr(main, "run_workspace_agent", route_specific_request)
    prompt = (
        "OMONUX BINANCE SPOT TESTNET EXECUTION TEST. Inspect the exchange connection, "
        "review account readiness, verify the trading safety controls, prepare the requested "
        "testnet workflow, and report every task's current status with evidence. "
        "Do not use paper trading as a substitute for this explicit testnet request."
    )
    assert len(prompt) > 100
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={"message": prompt})
        assert response.status_code == 200
        assert called["value"] is True
        assert response.json()["message"] == "Routed to the specific execution handler."
        assert response.json()["message"] == "Routed to the specific execution handler."


def test_testnet_operator_uses_internal_diagnostic_when_connection_is_ready(tmp_path, monkeypatch):
    from app import omonux_spot_testnet as spot

    monkeypatch.setattr(main, "DB", tmp_path / "assistant-testnet-routing-ready.db")

    async def forbidden_web_research(*args, **kwargs):
        raise AssertionError("Spot Testnet execution must not invoke web research")

    async def ready_diagnostic(exchange, symbol):
        return {
            "exchange": exchange,
            "symbol": symbol,
            "authenticated": True,
            "spot_trading_permitted": True,
            "emergency_stop": {"active": True},
            "ready_for_testnet_execution": False,
            "checks": {"authentication": {"status": "PASS", "evidence": "test"}, "emergency_stop": {"status": "PASS", "evidence": "active"}},
            "order_submitted": False,
        }

    monkeypatch.setattr(main, "run_web_research", forbidden_web_research)
    monkeypatch.setattr(spot, "operator_diagnostic", ready_diagnostic)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Run a Binance Spot Testnet execution test and check the connection."
        })
        assert response.status_code == 200
        body = response.json()
        assert body["data"]["next_step"] == "review_failed_checks"
        assert body["data"]["testnet"]["authenticated"] is True
        assert body["data"]["testnet"]["spot_trading_permitted"] is True
        assert body["data"]["testnet"]["emergency_stop"]["active"] is True
        assert body["data"]["order_submitted"] is False
        assert "No web research was used" not in body["message"]


def test_testnet_operator_uses_internal_workflow_not_web_research(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-testnet-routing.db")

    async def forbidden_web_research(*args, **kwargs):
        raise AssertionError("Spot Testnet execution must not invoke web research")

    monkeypatch.setattr(main, "run_web_research", forbidden_web_research)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Run a Binance Spot Testnet execution test and check the connection."
        })
        assert response.status_code == 200
        body = response.json()
        assert body["data"]["next_step"] == "review_failed_checks"
        assert body["data"]["order_submitted"] is False
        assert "No order was placed" in body["message"]


def test_operator_task_routes_testnet_to_internal_diagnostic(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "operator-task-testnet.db")
    called = {"prompt": None}

    async def internal_testnet_handler(prompt):
        called["prompt"] = prompt
        return {
            "kind": "result",
            "message": "Spot Testnet diagnostic completed. No order was placed.",
            "data": {
                "testnet": {
                    "exchange": "binance",
                    "environment": "TESTNET",
                    "authenticated": True,
                    "spot_trading_permitted": True,
                    "withdrawals_disabled": True,
                    "market_data": {"bid": "90000", "ask": "90001"},
                    "balances": {"USDT": {"free": "100"}, "BTC": {"free": "0.01"}},
                    "emergency_stop": {"active": True},
                    "order_submitted": False,
                }
            },
        }

    async def forbidden_ai(*args, **kwargs):
        raise AssertionError("Testnet Operator tasks must not call the AI specialist")

    monkeypatch.setattr(main, "run_workspace_agent", internal_testnet_handler)
    monkeypatch.setattr(main, "ask", forbidden_ai)

    prompt = "Run a Binance Spot Testnet diagnostic and report actual account readiness."
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/tasks", json={
            "agent": "sales",
            "title": "Binance Spot Testnet diagnostic",
            "prompt": prompt,
        })

    assert response.status_code == 200
    task = response.json()
    assert task["status"] == "completed"
    assert called["prompt"] == prompt
    assert "authenticated" in task["result"]
    assert "withdrawals_disabled" in task["result"]
    assert '"order_submitted": false' in task["result"]



def test_operator_executes_bounded_multi_step_allowlisted_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-sequence.db")

    async def planned(_message):
        return {
            "tool": "execute_sequence",
            "message": "I will inspect the workspace and then list recent tasks.",
            "args": {
                "steps": [
                    {"tool": "workspace_status", "args": {}},
                    {"tool": "list_tasks", "args": {}},
                ]
            },
        }

    monkeypatch.setattr(main, "_plan_workspace_action", planned)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Carry out two checks: inspect workspace counts, then list the recent saved tasks."
        })
        assert response.status_code == 200
        body = response.json()
        assert body["data"]["sequence"]["status"] == "completed"
        assert body["data"]["sequence"]["steps_requested"] == 2
        assert body["data"]["sequence"]["steps_completed"] == 2
        assert [item["tool"] for item in body["data"]["sequence"]["results"]] == [
            "workspace_status", "list_tasks"
        ]
        assert "completed 2 of 2" in body["message"].lower()
        assert "\n\n1. workspace_status" in body["message"]


def test_operator_rejects_unapproved_sequence_step_before_any_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-sequence-reject.db")

    async def planned(_message):
        return {
            "tool": "execute_sequence",
            "message": "",
            "args": {
                "steps": [
                    {"tool": "list_tasks", "args": {}},
                    {"tool": "run_shell_command", "args": {"command": "whoami"}},
                ]
            },
        }

    monkeypatch.setattr(main, "_plan_workspace_action", planned)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Carry out two checks and report the results."
        })
        assert response.status_code == 200
        assert response.json()["data"]["sequence"]["status"] == "rejected"
        assert response.json()["data"]["sequence"]["steps_completed"] == 0
        assert "Nothing was executed" in response.json()["message"]
        assert client.get("/api/v1/crm/leads").json() == []
        assert client.get("/api/v1/content").json() == []


def test_operator_rejects_oversized_sequence(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-sequence-size.db")

    async def planned(_message):
        return {
            "tool": "execute_sequence",
            "message": "",
            "args": {"steps": [{"tool": "list_tasks", "args": {}}] * 6},
        }

    monkeypatch.setattr(main, "_plan_workspace_action", planned)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Carry out several checks and report the results."
        })
        assert response.status_code == 200
        assert response.json()["data"]["sequence"]["status"] == "rejected"
        assert response.json()["data"]["sequence"]["steps_completed"] == 0



def test_operator_sequence_stops_when_a_write_step_needs_missing_user_data(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-sequence-missing-data.db")

    async def planned(_message):
        return {
            "tool": "execute_sequence",
            "message": "",
            "args": {
                "steps": [
                    {"tool": "create_lead", "args": {"name": "Invented Person"}},
                    {"tool": "list_tasks", "args": {}},
                ]
            },
        }

    monkeypatch.setattr(main, "_plan_workspace_action", planned)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/assistant/command", json={
            "message": "Carry out two steps: add a lead from my notes, then list recent tasks."
        })
        assert response.status_code == 200
        sequence = response.json()["data"]["sequence"]
        assert sequence["status"] == "partial"
        assert sequence["steps_completed"] == 0
        assert sequence["results"][0]["status"] == "blocked"
        assert len(sequence["results"]) == 1
        assert client.get("/api/v1/crm/leads").json() == []



def test_operator_task_card_uses_internal_tools_for_workspace_and_task_inspection(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "operator-read-only-inspection.db")

    async def forbidden_general_ai(*args, **kwargs):
        raise AssertionError("Workspace reads must use AgentForge tools, not a general chat answer.")

    monkeypatch.setattr(main, "ask", forbidden_general_ai)
    prompt = (
        "Carry out these two actions in sequence: inspect the workspace and report its "
        "current status and counts; retrieve the latest saved tasks and report their statuses. "
        "Do not create anything or modify any records."
    )
    assert main.is_workspace_read_sequence_request(prompt)

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/tasks", json={
            "agent": "research",
            "title": "Read-only workspace inspection",
            "prompt": prompt,
        })
        assert response.status_code == 200
        task = response.json()
        assert task["status"] == "completed"
        assert "completed 2 of 2 planned steps" in task["result"].lower()
        assert "workspace_status: completed" in task["result"]
        assert "list_tasks: completed" in task["result"]
        assert '"sequence"' in task["result"]
        assert client.get("/api/v1/crm/leads").json() == []
        assert client.get("/api/v1/content").json() == []


def test_research_task_falls_back_when_all_free_sources_time_out(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "research-fallback.db")
    calls = {"model": 0, "web": 0}

    async def failed_web_research(*args, **kwargs):
        calls["web"] += 1
        return {
            "kind": "error",
            "message": "AgentForge could not retrieve live web results (Bing RSS: timed out).",
            "diagnostics": {
                "provider_failures": [{"provider": "Bing RSS", "category": "timeout"}]
            },
        }

    async def offline_model(agent, prompt):
        calls["model"] += 1
        assert agent == "research"
        assert "never claim that you searched successfully" in prompt.lower()
        return "Here is general background guidance, with current facts clearly unverified."

    monkeypatch.setattr(main, "run_web_research", failed_web_research)
    monkeypatch.setattr(main, "ask_model", offline_model)

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/tasks", json={
            "agent": "research",
            "title": "Research fallback test",
            "prompt": "Find the latest information about selling digital products online.",
        })

    assert response.status_code == 200
    task = response.json()
    assert task["status"] == "completed"
    assert "general background guidance" in task["result"]
    assert "Live-source status: unavailable" in task["result"]
    assert "no live facts or citations have been verified" in task["result"]
    assert calls == {"model": 1, "web": 1}


def test_operator_research_timeout_returns_structured_offline_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "operator-research-fallback.db")

    async def failed_web_research(*args, **kwargs):
        return {
            "kind": "error",
            "message": "All free search providers timed out.",
            "diagnostics": {"provider_failures": [{"provider": "DuckDuckGo", "category": "timeout"}]},
        }

    async def offline_model(agent, prompt):
        return "I can explain the general approach, but cannot verify today's prices."

    monkeypatch.setattr(main, "run_web_research", failed_web_research)
    monkeypatch.setattr(main, "ask_model", offline_model)

    result = main.asyncio.run(main.run_workspace_agent(
        "Search the web for current options for selling products online."
    ))

    assert result["kind"] == "result"
    assert result["data"]["research_mode"] == "offline_fallback"
    assert result["data"]["live_sources_verified"] == 0
    assert "Live-source status: unavailable" in result["message"]
    assert "cannot verify today's prices" in result["message"]

def test_operator_sales_question_reads_real_pipeline_and_does_not_invent_paid_orders(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "assistant-sales-activity.db")

    async def forbidden_general_ai(*args, **kwargs):
        raise AssertionError("Sales status must use verified internal records, not a generic AI answer.")

    monkeypatch.setattr(main, "ask", forbidden_general_ai)
    assert main.is_sales_activity_request("chek have we made any sale")

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        # Seed one CRM lead. A won lead is still not a confirmed payment.
        response = client.post("/api/v1/crm/leads", json={
            "name": "Test Prospect", "email": "prospect@example.com",
            "company": "Example Co", "stage": "won", "notes": "Test record"
        })
        assert response.status_code == 200

        result = client.post("/api/v1/assistant/command", json={
            "message": "chek have we made any sale"
        })
        assert result.status_code == 200
        body = result.json()
        report = body["data"]["sales_activity"]
        assert report["crm_leads_total"] == 1
        assert report["crm_won_leads"] == 1
        assert report["confirmed_sales_tracking"] == "not_connected"
        assert report["confirmed_sales_count"] is None
        assert report["orders_tracking"] == "not_connected"
        assert report["orders_count"] is None
        assert "not proof of a paid sale" in body["message"]
        assert "verified business order/payment ledger" in body["message"]


def test_operator_sales_task_card_uses_internal_read_only_report(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "operator-sales-activity.db")

    async def forbidden_general_ai(*args, **kwargs):
        raise AssertionError("Sales status task cards must use internal records.")

    monkeypatch.setattr(main, "ask", forbidden_general_ai)
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/tasks", json={
            "agent": "sales",
            "title": "Check sales",
            "prompt": "Have we made any sales or received orders?"
        })
        assert response.status_code == 200
        task = response.json()
        assert task["status"] == "completed"
        assert "confirmed sales and order totals cannot be reported" in task["result"]
