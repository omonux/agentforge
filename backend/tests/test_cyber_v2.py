import json

import pytest
from fastapi.testclient import TestClient

from app import (
    cyber_ai,
    cyber_cli,
    cyber_playbooks,
    cyber_rulepacks,
    cyber_store,
    cyber_triage,
    cyberlab_schema,
    main,
)


AUTH_ENV = {
    "SESSION_SECRET": "test-session-secret-that-is-long-enough-123456",
    "ADMIN_PASSWORD": "strong-test-password-12345",
    "ADMIN_PASSWORD_SALT": "test-salt-0123456789abcdef",
    "COOKIE_SECURE": "false",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "cyber-v2-test.db"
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
    monkeypatch.delenv("CYBER_RULEPACK_DIR", raising=False)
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


def test_triage_fingerprint_dedupe_scoring_and_sarif():
    a = cyber_triage.enrich_finding({"id": "code-eval", "title": "Dynamic code execution", "severity": "high", "location": "line 4", "confidence": "likely"}, "code_review")
    b = cyber_triage.enrich_finding({"id": "code-eval", "title": "Dynamic code execution", "severity": "high", "location": "line 99", "confidence": "likely"}, "code_review")
    assert a["fingerprint"] == b["fingerprint"]
    assert 0 < a["risk_score"] <= 100
    deduped = cyber_triage.dedupe_findings([a, b], "code_review")
    assert len(deduped) == 1
    assert deduped[0]["occurrences"] == 2

    sarif = cyber_triage.findings_to_sarif(deduped)
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    assert run["results"][0]["ruleId"] == "code-eval"
    assert run["results"][0]["partialFingerprints"]["omonuxCyberFingerprint"] == a["fingerprint"]
    assert run["results"][0]["locations"][0]["physicalLocation"]["region"]["startLine"] == 4


def test_playbook_execution_produces_events_coverage_and_dedupes():
    result = cyber_playbooks.execute_playbook("eval(x)\n\neval(y)\n", intent="code_review")
    assert result["playbook"]["id"] == "code-security-review"
    creation = [f for f in result["findings"] if f["id"] == "code-eval"]
    assert len(creation) == 1
    assert creation[0]["occurrences"] == 2
    agents = [event["agent"] for event in result["agent_events"]]
    assert agents == ["coordinator", "static_analyst", "quality_reviewer", "report_writer"]
    coverage = result["coverage"]
    assert coverage["stages_planned"] == coverage["stages_completed"] == 4
    assert coverage["stages_failed"] == 0
    assert coverage["findings_raw"] >= 2
    assert coverage["findings_deduplicated"] >= 1
    assert coverage["rules_evaluated"] > 10
    assert all(f.get("fingerprint") for f in result["findings"])


def test_composite_playbook_runs_multiple_specialists():
    text = (
        "import requests\n"
        "requests.get(url, verify=False)\n"
        "COOKIE_SECURE=false\n"
        "DEBUG=true\n"
        "fastapi>=0.115\n"
        "requests\n"
    )
    result = cyber_playbooks.execute_playbook(text, "comprehensive-local-review")
    assert result["playbook"]["intent"] == "composite_review"
    assert result["coverage"]["engine_sources"] == 3
    ids = {f["id"] for f in result["findings"]}
    assert "code-tls-verify-disabled" in ids
    assert "config-insecure-cookie" in ids
    assert "dep-unpinned" in ids
    agents = [event["agent"] for event in result["agent_events"]]
    assert "static_analyst" in agents and "config_analyst" in agents and "dependency_analyst" in agents
    assert result["details"]["mode"] == "composite local review"
    assert set(result["details"]["engines"]) == {"code_review", "config_review", "dependency_analysis"}


def test_custom_rulepacks_are_validated_and_applied(tmp_path, monkeypatch):
    builtin = cyber_rulepacks.list_rulepacks()
    assert any(pack["id"] == "omonux-extended-defensive" for pack in builtin["packs"])

    pack_dir = tmp_path / "rulepacks"
    pack_dir.mkdir()
    (pack_dir / "custom.json").write_text(
        json.dumps(
            {
                "id": "team-pack",
                "name": "Team defensive rules",
                "version": "1.2",
                "rules": [
                    {
                        "id": "custom-test-rule",
                        "title": "Custom defensive test rule",
                        "severity": "high",
                        "pattern": r"dangerous_call\s*\(",
                        "explanation": "A dangerous call was detected.",
                        "remediation": "Replace with a safe alternative.",
                        "confidence": "likely",
                        "owasp": "A03:2021",
                    },
                    {
                        "id": "bad-regex",
                        "title": "Broken",
                        "severity": "low",
                        "pattern": "(",
                    },
                    {
                        "id": "nested-quantifier",
                        "title": "Unsafe quantifier",
                        "severity": "low",
                        "pattern": "(a+)+$",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CYBER_RULEPACK_DIR", str(pack_dir))
    rules, meta = cyber_rulepacks.get_code_rules()
    custom_rules = [rule for rule in rules if rule["pack"] == "team-pack"]
    assert [rule["id"] for rule in custom_rules] == ["pack-custom-test-rule"]
    assert meta["custom_packs"][0]["id"] == "team-pack"
    assert meta["custom_errors"]

    result = cyber_playbooks.execute_playbook("dangerous_call(user_input)\n", intent="code_review")
    assert "pack-custom-test-rule" in {finding["id"] for finding in result["findings"]}
    listed = cyber_rulepacks.list_rulepacks()
    custom = [pack for pack in listed["packs"] if pack["kind"] == "custom"]
    assert custom and custom[0]["id"] == "team-pack"
    assert custom[0]["errors"]


def test_plan_sanitization_removes_unknown_tools():
    raw = {
        "title": "Plan",
        "summary": "Summary",
        "approach": "Approach",
        "tools": ["static-code-review", "nmap", "shell-exec"],
        "steps": [
            {"title": "Run static review", "tool": "static-code-review", "detail": "ok"},
            {"title": "Attack target", "tool": "nmap", "detail": "not allowed"},
        ],
        "cautions": ["stay local"],
    }
    sanitized = cyber_ai.sanitize_plan(raw)
    assert sanitized["tools"] == ["static-code-review"]
    assert set(sanitized["dropped_tools"]) == {"nmap", "shell-exec"}
    assert len(sanitized["steps"]) == 2
    assert sanitized["steps"][0]["tool"] == "static-code-review"
    assert sanitized["steps"][1]["tool"] == ""
    assert sanitized["steps"][1]["advisory"] is True
    assert sanitized["cautions"] == ["stay local"]


def test_cli_analyze_export_and_fail_on(tmp_path, capsys):
    source = tmp_path / "app.py"
    source.write_text("def f(x):\n    eval(x)\n", encoding="utf-8")

    assert cyber_cli.main(["analyze", "code", str(source), "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == "omonux-cyber-cli/2.0"
    assert payload["playbook"]["id"] == "code-security-review"
    assert any(f["id"] == "code-eval" for f in payload["findings"])

    assert cyber_cli.main(["analyze", "code", str(source), "--format", "sarif", "--fail-on", "high"]) == 2
    sarif = json.loads(capsys.readouterr().out)
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "OMONUX CYBER CLI"

    export_path = tmp_path / "report-export.json"
    export_path.write_text(
        json.dumps(
            {
                "report": {
                    "id": "r1",
                    "title": "Export test",
                    "severity": "high",
                    "findings": payload["findings"],
                    "body": "# Export test\n\nBody",
                }
            }
        ),
        encoding="utf-8",
    )
    assert cyber_cli.main(["export", str(export_path), "--format", "sarif"]) == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["version"] == "2.1.0"
    assert exported["runs"][0]["automationDetails"]["id"] == "r1"

    assert cyber_cli.main(["export", str(export_path), "--format", "skill"]) == 0
    skill = capsys.readouterr().out
    assert skill.startswith("---\nname: omonux-cyber-")


def test_api_playbooks_rulepacks_interop(client):
    playbooks = client.get("/api/v1/cyber/playbooks").json()
    ids = {playbook["id"] for playbook in playbooks["playbooks"]}
    assert "code-security-review" in ids
    assert "comprehensive-local-review" in ids
    assert len(playbooks["agents"]) >= 10
    assert "static-code-review" in playbooks["allowed_local_tools"]

    rulepacks = client.get("/api/v1/cyber/rulepacks").json()
    assert any(pack["id"] == "omonux-extended-defensive" for pack in rulepacks["packs"])

    interop = client.get("/api/v1/cyber/interop").json()
    assert len(interop["reuse_evaluation"]["evaluated"]) == 3
    assert interop["local_environment"]["external_process_execution"] is False
    assert interop["local_environment"]["credential_directories_read"] is False
    assert interop["tool_manifest"]["requires_network"] is False


def test_api_campaign_task_findings_lifecycle_and_exports(client):
    objective = (
        "Review this mixed evidence locally:\n"
        "requests.get(url, verify=False)\n"
        "COOKIE_SECURE=false\n"
        "DEBUG=true\n"
        "fastapi>=0.115\n"
        "requests\n"
    )
    first = client.post(
        "/api/v1/cyber/tasks",
        json={"objective": objective, "playbook_id": "comprehensive-local-review"},
    )
    assert first.status_code == 200, first.text
    payload = first.json()
    task = payload["task"]
    assert task["intent"] == "composite_review"
    assert task["result"]["playbook_id"] == "comprehensive-local-review"
    assert task["result"]["coverage"]["stages_completed"] >= 5
    report_id = payload["report"]["id"]
    assert "## Coverage" in payload["report"]["body"]
    assert "## Agent transcript" in payload["report"]["body"]

    detail = client.get(f"/api/v1/cyber/tasks/{task['id']}").json()
    assert len(detail["agent_events"]) >= 5
    assert {event["agent"] for event in detail["agent_events"]} >= {
        "coordinator",
        "static_analyst",
        "config_analyst",
        "dependency_analyst",
        "quality_reviewer",
        "report_writer",
    }

    findings = client.get("/api/v1/cyber/findings").json()
    assert findings["findings"]
    assert findings["summary"]["total"] == len(findings["findings"])
    target = findings["findings"][0]

    triaged = client.patch(
        f"/api/v1/cyber/findings/{target['id']}",
        json={"status": "accepted", "note": "Tracked in remediation backlog"},
    )
    assert triaged.status_code == 200
    assert triaged.json()["finding"]["status"] == "accepted"
    assert triaged.json()["finding"]["triage_note"] == "Tracked in remediation backlog"
    assert client.patch(f"/api/v1/cyber/findings/{target['id']}", json={"status": "bogus"}).status_code == 422
    assert client.patch("/api/v1/cyber/findings/does-not-exist", json={"status": "fixed"}).status_code == 404

    second = client.post(
        "/api/v1/cyber/tasks",
        json={"objective": objective, "playbook_id": "comprehensive-local-review"},
    )
    assert second.status_code == 200
    refetched = client.get(f"/api/v1/cyber/findings/{target['id']}").json()["finding"]
    assert refetched["occurrences"] == 2
    assert refetched["status"] == "accepted"

    for fmt, marker in (("markdown", "# "), ("json", '"schema": "omonux-cyber-report/2.0"'), ("sarif", '"version": "2.1.0"'), ("skill", "---")):
        exported = client.get(f"/api/v1/cyber/reports/{report_id}/export", params={"format": fmt})
        assert exported.status_code == 200, exported.text
        envelope = exported.json()
        assert envelope["format"] == fmt
        assert marker in envelope["content"]
        assert envelope["filename"]
    sarif = client.get(f"/api/v1/cyber/reports/{report_id}/export", params={"format": "sarif"}).json()
    sarif_data = json.loads(sarif["content"])
    assert sarif_data["runs"][0]["results"]
    assert client.get("/api/v1/cyber/reports/nope/export").status_code == 404

    status = client.get("/api/v1/cyber/status").json()
    assert status["findings"]["total"] >= len(findings["findings"])
    assert status["playbooks"] >= 10


def test_api_chat_with_explicit_playbook_and_unknown_playbook(client):
    response = client.post(
        "/api/v1/cyber/chat",
        json={"message": "Please assess this function:\n```python\neval(user_input)\n```", "playbook_id": "code-security-review"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["intent"] == "code_review"
    assert data["task_id"] and data["report_id"]

    missing = client.post("/api/v1/cyber/chat", json={"message": "hello", "playbook_id": "no-such-playbook"})
    assert missing.status_code == 400
    missing_task = client.post(
        "/api/v1/cyber/tasks",
        json={"objective": "hello", "playbook_id": "no-such-playbook"},
    )
    assert missing_task.status_code == 404
