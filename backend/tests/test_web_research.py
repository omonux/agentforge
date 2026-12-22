import asyncio

import pytest

from app import web_research
from app import main


def login(client, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "web-research-test-session-secret-0123456789")
    monkeypatch.setenv("ADMIN_PASSWORD", "web-research-test-password")
    monkeypatch.setenv("ADMIN_PASSWORD_SALT", "web-research-test-salt-0123456789")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    response = client.post("/api/v1/auth/login", json={
        "username": "owner", "password": "web-research-test-password"
    })
    assert response.status_code == 200
    client.headers.update({"X-CSRF-Token": client.cookies["agentforge_csrf"]})


def test_web_research_intent_detects_current_and_website_questions():
    assert web_research.is_web_research_request("Research the current Nigerian AI automation market")
    assert web_research.is_web_research_request("What is the latest AI news today?")
    assert web_research.is_web_research_request("Please inspect https://example.com/about")
    assert web_research.is_web_research_request("Search the web for official pricing sources")
    assert not web_research.is_web_research_request("Who created AgentForge?")
    assert not web_research.is_web_research_request("Write a fictional story about a robot")


def test_unsafe_and_non_web_schemes_are_rejected():
    assert web_research._valid_http_url("javascript:alert(1)") is None
    assert web_research._valid_http_url("file:///etc/passwd") is None
    assert web_research._valid_http_url("https://user:pass@example.com/") is None
    assert asyncio.run(web_research._is_public_url("http://127.0.0.1/admin")) is False
    assert asyncio.run(web_research._is_public_url("http://localhost/")) is False


def test_duckduckgo_parser_extracts_title_redirect_url_and_snippet():
    parser = web_research._DuckDuckGoParser()
    parser.feed(
        '<a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Farticle">Example result</a>'
        '<a class="result__snippet">A useful source description.</a>'
    )
    assert len(parser.results) == 1
    assert parser.results[0]["title"] == "Example result"
    assert parser.results[0]["url"] == "https://example.com/article"
    assert parser.results[0]["snippet"] == "A useful source description."


def test_research_relevance_filter_rejects_search_portals_and_unrelated_results():
    assert not web_research._matches_research_query({
        "title": "Google", "url": "https://www.google.com/xhtml/search", "snippet": "Search"
    }, "latest NVIDIA AI news")
    assert not web_research._matches_research_query({
        "title": "Yahoo Search", "url": "https://search.yahoo.com/", "snippet": "Trending searches"
    }, "latest NVIDIA AI news")
    assert not web_research._matches_research_query({
        "title": "Google AI Search updates", "url": "https://blog.google/products/search/",
        "snippet": "Gemini search features"
    }, "latest NVIDIA AI news")
    assert web_research._matches_research_query({
        "title": "NVIDIA announces new AI platform", "url": "https://nvidianews.nvidia.com/news/ai-platform",
        "snippet": "NVIDIA AI infrastructure announcement"
    }, "latest NVIDIA AI news")


def test_research_relevance_requires_multiple_concepts_for_multi_term_queries():
    query = "latest NVIDIA AI news"
    assert not web_research._matches_research_query({
        "title": "Home - SEARCH", "url": "https://www.search.org/",
        "snippet": "AI resources and announcements"
    }, query)
    assert not web_research._matches_research_query({
        "title": "AI industry update", "url": "https://example.com/ai",
        "snippet": "General artificial intelligence news"
    }, query)
    assert web_research._matches_research_query({
        "title": "NVIDIA announces new AI platform", "url": "https://nvidianews.nvidia.com/news/ai-platform",
        "snippet": "NVIDIA AI infrastructure announcement"
    }, query)


def test_workspace_command_routes_current_research_directly_to_live_pipeline(monkeypatch):
    calls = []

    async def fake_web(query, urls=None, max_sources=6, agent="research"):
        calls.append(query)
        return {"kind": "result", "message": "Verified live research.", "data": {"research_mode": "live_web"}}

    monkeypatch.setattr(main, "run_web_research", fake_web)
    result = asyncio.run(main.workspace_assistant_command(
        main.WorkspaceAssistantRequest(message="Search the live web for the latest NVIDIA AI news")
    ))
    assert result["message"] == "Verified live research."
    assert calls == ["Search the live web for the latest NVIDIA AI news"]


def test_multi_provider_search_deduplicates_and_keeps_partial_results(monkeypatch):
    async def tavily(query, key, limit):
        return [{
            "title": "Current AI market report A", "url": "https://example.com/a",
            "snippet": "Tavily source A", "provider": "Tavily", "published": "2026-12-20"
        }]

    async def brave(query, key, limit):
        return [{
            "title": "Current AI market report A duplicate", "url": "https://example.com/a/",
            "snippet": "Duplicate source", "provider": "Brave Search", "published": ""
        }, {
            "title": "Current AI market report B", "url": "https://example.org/b",
            "snippet": "Brave source B", "provider": "Brave Search", "published": ""
        }]

    async def serper(query, key, limit):
        raise RuntimeError("provider is temporarily unavailable")

    async def duckduckgo(query, limit):
        return [{
            "title": "Current AI market report C", "url": "https://example.net/c",
            "snippet": "Fallback source C", "provider": "DuckDuckGo", "published": ""
        }]

    async def fetch(source):
        return {**source, "fetch_status": "read", "page_text": "Verified page text."}

    async def public_url(_url):
        return True

    monkeypatch.setattr(web_research, "_is_public_url", public_url)
    monkeypatch.setattr(web_research, "_search_tavily", tavily)
    monkeypatch.setattr(web_research, "_search_brave", brave)
    monkeypatch.setattr(web_research, "_search_serper", serper)
    monkeypatch.setattr(web_research, "_search_duckduckgo", duckduckgo)
    monkeypatch.setattr(web_research, "_search_bing_rss", duckduckgo)
    monkeypatch.setattr(web_research, "_search_google_news_rss", duckduckgo)
    monkeypatch.setattr(web_research, "_fetch_page", fetch)

    result = asyncio.run(web_research.search_and_read_web(
        "current AI market",
        tavily_api_key="test-tavily-key",
        brave_search_api_key="test-brave-key",
        serper_api_key="test-serper-key",
        max_sources=6,
    ))
    assert [item["url"] for item in result["sources"]] == [
        "https://example.com/a", "https://example.org/b", "https://example.net/c"
    ]
    assert result["providers_used"] == ["Tavily", "Brave Search", "Bing RSS", "Google News RSS", "DuckDuckGo"]
    assert any("Serper" in error for error in result["provider_errors"])
    assert result["pages_read"] == 3
    assert all(item["fetch_status"] == "read" for item in result["sources"])


def test_web_research_fails_explicitly_when_every_provider_is_unavailable(monkeypatch):
    async def failed(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(web_research, "_search_tavily", failed)
    monkeypatch.setattr(web_research, "_search_duckduckgo", failed)
    monkeypatch.setattr(web_research, "_search_bing_rss", failed)
    monkeypatch.setattr(web_research, "_search_google_news_rss", failed)
    with pytest.raises(web_research.WebResearchUnavailable, match="could not retrieve live web results"):
        asyncio.run(web_research.search_and_read_web(
            "current research topic", tavily_api_key="test-key"
        ))



def test_rss_search_parser_extracts_independent_results(monkeypatch):
    class Response:
        text = """<?xml version="1.0"?><rss><channel>
        <item><title>Latest AI report</title><link>https://example.com/ai</link>
        <description>Report summary</description><pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate></item>
        </channel></rss>"""

    async def request(*args, **kwargs):
        return Response()

    monkeypatch.setattr(web_research, "_request", request)
    result = asyncio.run(web_research._search_bing_rss("latest AI", 3))
    assert result[0]["provider"] == "Bing RSS"
    assert result[0]["url"] == "https://example.com/ai"
    assert result[0]["published"].startswith("Mon, 21 Dec 2026")


def test_no_key_search_fallbacks_survive_duckduckgo_timeout(monkeypatch):
    async def failed(*args, **kwargs):
        raise RuntimeError("offline")

    async def good(*args, **kwargs):
        return [{
            "title": "Independent AI research result", "url": "https://example.org/live",
            "snippet": "Live AI result from independent provider", "provider": "Bing RSS", "published": ""
        }]

    async def fetch(source):
        return {**source, "fetch_status": "read", "page_text": "Current page content"}

    async def public_url(_url):
        return True

    monkeypatch.setattr(web_research, "_search_duckduckgo", failed)
    monkeypatch.setattr(web_research, "_search_bing_rss", good)
    monkeypatch.setattr(web_research, "_search_google_news_rss", failed)
    monkeypatch.setattr(web_research, "_is_public_url", public_url)
    monkeypatch.setattr(web_research, "_fetch_page", fetch)
    result = asyncio.run(web_research.search_and_read_web("latest AI news"))
    assert result["providers_used"] == ["Bing RSS"]
    assert any("DuckDuckGo" in error for error in result["provider_errors"])
    assert result["pages_read"] == 1


def test_research_agent_uses_live_sources_before_model_synthesis(monkeypatch):
    captured = {}

    async def fake_search(query, **kwargs):
        captured["query"] = query
        return {
            "query": query,
            "sources": [{
                "id": 1,
                "title": "Official research source",
                "url": "https://example.com/report",
                "provider": "Tavily",
                "published": "2026-12-20",
                "snippet": "Official report excerpt",
                "fetch_status": "read",
                "page_text": "Full public report text.",
            }],
            "providers_used": ["Tavily"],
            "provider_errors": [],
            "pages_read": 1,
            "page_fetch_failures": 0,
        }

    async def fake_model(agent, prompt):
        captured["agent"] = agent
        captured["prompt"] = prompt
        return "The official source reports a documented finding [1]."

    monkeypatch.setattr(main, "search_and_read_web", fake_search)
    monkeypatch.setattr(main, "ask_model", fake_model)
    monkeypatch.setattr(main, "secret_or_env", lambda *args: "")

    result = asyncio.run(main.run_web_research("Investigate the current Nigerian AI market"))
    assert captured["agent"] == "research"
    assert "LIVE WEB SOURCES" in captured["prompt"]
    assert "Full public report text." in captured["prompt"]
    assert "https://example.com/report" in result["message"]
    assert result["data"]["research_mode"] == "live_web"
    assert result["data"]["pages_read"] == 1
    assert "page_text" not in result["data"]["sources"][0]


def test_research_specialist_dispatches_to_web_research(monkeypatch):
    calls = []

    async def fake_web(query, urls=None, max_sources=6, agent="research"):
        calls.append((query, agent))
        return {"message": "Live web result with sources."}

    monkeypatch.setattr(main, "run_web_research", fake_web)
    response = asyncio.run(main.ask("research", "Investigate current international SaaS pricing"))
    assert response == "Live web result with sources."
    assert calls == [("Investigate current international SaaS pricing", "research")]


def test_non_research_specialist_does_not_repeat_orchestration_research(monkeypatch):
    calls = []

    async def fake_web(query, urls=None, max_sources=6, agent="research"):
        calls.append((query, agent))
        return {"message": "Web-grounded specialist response."}

    async def fake_model(agent, prompt):
        return "Sales strategy based on the verified Research dependency."

    monkeypatch.setattr(main, "run_web_research", fake_web)
    monkeypatch.setattr(main, "ask_model", fake_model)
    prompt = (
        "Build a B2B sales plan. Use the Research agent's verified findings. "
        "Original objective: Research the current Nigerian market and report current status."
    )
    response = asyncio.run(main.ask("sales", prompt))
    assert response == "Sales strategy based on the verified Research dependency."
    assert calls == []


def test_non_research_specialist_browses_when_explicitly_asked():
    assert web_research.requires_live_web("sales", "Search the web for current B2B SaaS competitor pricing")
    assert web_research.requires_live_web("content", "Create a news video and browse the web for today's official headlines")
    assert web_research.requires_live_web("support", "Read this website https://example.com/support")
    assert not web_research.requires_live_web("sales", "Use the Research agent's findings to prepare a sales plan")


def test_connect_api_exposes_optional_independent_search_providers(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main, "DB", tmp_path / "web-research-connect.db")
    monkeypatch.setenv("SECRET_ENCRYPTION_KEY", "")
    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.get("/api/v1/connect-api")
        assert response.status_code == 200
        service = next(item for item in response.json()["services"] if item["id"] == "web_research")
        fields = {item["name"] for item in service["fields"]}
        assert {"tavily_api_key", "brave_search_api_key", "serper_api_key"} <= fields
        assert service["testable"] is True
        assert service["configured"] is True  # no-key DuckDuckGo fallback is always available as a configured route
