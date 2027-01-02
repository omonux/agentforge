import json

from app import cyber_analysis as analysis


def test_classifies_defensive_intents():
    assert analysis.classify_intent("Review this Python code:\n```python\ndef f(x):\n    return eval(x)\n```")[0] == "code_review"
    assert analysis.classify_intent("Review my configuration: COOKIE_SECURE=false and DEBUG=true")[0] == "config_review"
    assert analysis.classify_intent("Check this requirements.txt for supply-chain risks")[0] == "dependency_analysis"
    assert analysis.classify_intent("Help triage these incident logs with failed login attempts")[0] == "incident_support"
    assert analysis.classify_intent("Give me a beginner IDOR lab using OWASP Juice Shop")[0] == "lab_training"
    assert analysis.classify_intent("Design a security monitoring plan for my API")[0] == "monitoring_design"
    assert analysis.classify_intent("Extract indicators of compromise from this threat intel text CVE-2024-1234")[0] == "threat_intel"
    assert analysis.classify_intent("Review the security architecture of this application")[0] == "architecture_review"
    assert analysis.classify_intent("Hello, what can you do?")[0] == "general_question"


def test_code_scan_finds_risky_patterns_and_redacts_secrets():
    code = (
        "import subprocess\n"
        "def run(user_input):\n"
        "    eval(user_input)\n"
        "    subprocess.run(user_input, shell=True)\n"
        "    api_key = \"sk-live-verysecretvalue123456\"\n"
        "    return pickle.loads(user_input)\n"
    )
    result = analysis.scan_code(code)
    ids = {finding["id"] for finding in result["findings"]}
    assert "code-eval" in ids
    assert "code-shell-true" in ids
    assert "code-hardcoded-secret" in ids
    assert "code-unsafe-deserialization" in ids
    blob = json.dumps(result)
    assert "sk-live-verysecretvalue123456" not in blob
    secret_finding = next(f for f in result["findings"] if f["id"] == "code-hardcoded-secret")
    assert "[redacted]" in secret_finding["evidence"] or "…" in secret_finding["evidence"]


def test_placeholder_secrets_are_not_flagged():
    result = analysis.scan_code('api_key = "your_api_key_here"\npassword = "EXAMPLE_PLACEHOLDER"\n')
    assert not any(f["id"] == "code-hardcoded-secret" for f in result["findings"])


def test_config_scan_flags_unsafe_flags():
    config = (
        "COOKIE_SECURE=false\n"
        "DEBUG=true\n"
        "CORS_ORIGINS=*\n"
        "SESSION_SECRET=changeme-please\n"
        "LIVE_TRADING_ENABLED=true\n"
        "DATABASE_URL=postgres://user:pass@db/app?sslmode=disable\n"
    )
    result = analysis.scan_config(config)
    ids = {finding["id"] for finding in result["findings"]}
    assert "config-insecure-cookie" in ids
    assert "config-debug" in ids
    assert "config-wildcard-cors" in ids
    assert "config-placeholder-secret" in ids
    assert "config-live-money-enabled" in ids
    assert "config-db-tls-disabled" in ids


def test_dependency_analysis_flags_unpinned_and_url_sources():
    manifest = "fastapi>=0.115\nrequests\n--extra-index-url http://insecure.example/simple\ninternal-tool @ git+https://example.com/repo.git\nflask==3.0.0\n"
    result = analysis.analyze_dependencies(manifest)
    ids = {finding["id"] for finding in result["findings"]}
    assert "dep-range" in ids
    assert "dep-unpinned" in ids
    assert "dep-insecure-index" in ids
    assert "dep-url-source" in ids
    assert result["details"]["package_count"] >= 4


def test_dependency_analysis_reads_package_json():
    result = analysis.analyze_dependencies('{"dependencies":{"react":"^18.3.1","left-pad":"*","local":"file:../x"}}')
    ids = {finding["id"] for finding in result["findings"]}
    assert "dep-unpinned" in ids
    assert "dep-url-source" in ids


def test_incident_triage_extracts_indicators_and_suspicious_events():
    logs = (
        "2026-01-01T10:00:00Z failed login for admin from 203.0.113.10\n"
        "2026-01-01T10:00:05Z failed login for admin from 203.0.113.10\n"
        "2026-01-01T10:00:10Z accepted login for admin from 203.0.113.10 after 3 fail\n"
        "2026-01-01T10:01:00Z denied access to /admin from 203.0.113.10\n"
    )
    result = analysis.analyze_incident(logs)
    assert "203.0.113.10" in result["details"]["ips"]
    assert result["details"]["line_count"] == 4
    assert len(result["findings"]) >= 1


def test_lab_catalog_is_defensive_and_local_only():
    result = analysis.lab_guidance("I want a lab about IDOR and SQL injection")
    assert result["details"]["labs"]
    for lab in result["details"]["labs"]:
        assert lab["environment"]
        assert lab["defensive_lesson"]
        assert "juice" in lab["environment"].lower() or "dvwa" in lab["environment"].lower() or "local" in lab["environment"].lower() or "docker" in lab["environment"].lower() or "workspace" in lab["environment"].lower() or "whiteboard" in lab["environment"].lower() or "supplied" in lab["environment"].lower()


def test_report_builds_markdown_with_severity_counts():
    findings = [analysis._finding("test", "Test issue", "high", "line 1", "x=1", "explanation", "remediation")]
    report = analysis.build_report(
        intent="code_review",
        objective="test objective",
        plan=analysis.deterministic_plan("code_review", "test"),
        findings=findings,
        details={"note": "local only"},
        summary="one finding",
        provider="deterministic",
        generated_at="2026-01-01T00:00:00Z",
    )
    assert report["severity"] == "high"
    assert report["counts"]["high"] == 1
    assert "# Static source-code security review" in report["body"]
    assert "Test issue" in report["body"]
    assert "Limitations" in report["body"]
