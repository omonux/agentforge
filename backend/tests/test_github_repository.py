from app.github_repository import _choose_files, _repo_name


def test_repository_file_selection_is_bounded_and_includes_core_context():
    entries = [
        {"type": "blob", "path": path, "sha": f"sha-{index}"}
        for index, path in enumerate(
            [
                "README.md",
                "backend/app/main.py",
                "backend/app/agent_orchestrator.py",
                "backend/app/admin_console.py",
                "backend/app/connect_api.py",
                "backend/app/omonux_integrations.py",
                "backend/tests/test_auth.py",
                "backend/tests/test_trading_safety.py",
                "apps/web/src/App.tsx",
                "node_modules/package/index.js",
            ]
        )
    ]
    selected = _choose_files(entries, "security", "audit authentication and trading security")
    paths = [item["path"] for item in selected]
    assert len(paths) <= 8
    assert "backend/app/main.py" in paths
    assert "backend/app/admin_console.py" in paths
    assert all("node_modules" not in path for path in paths)


def test_repository_name_rejects_url_or_path_injection(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "omonux/agentforge")
    assert _repo_name() == "omonux/agentforge"
    monkeypatch.setenv("GITHUB_REPOSITORY", "https://github.com/omonux/agentforge")
    try:
        _repo_name()
    except ValueError as exc:
        assert "owner/repository" in str(exc)
    else:
        raise AssertionError("Invalid repository URL must be rejected")
