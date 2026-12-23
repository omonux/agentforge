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


def test_ambiguous_single_word_query_does_not_accept_keyword_collision():
    task_tv_source = {
        "title": "Task (TV series)",
        "url": "https://en.wikipedia.org/wiki/Task_(TV_series)",
        "snippet": "Task is an American crime drama television series.",
    }
    # "Task" alone is ambiguous; an unrelated title match is not enough.
    assert not web_research._matches_research_query(task_tv_source, "Task")
    assert not web_research._matches_page_content({
        **task_tv_source,
        "page_text": (
            "Task is an American crime drama television series created for television. "
            "The article describes its cast, production, episodes and broadcast history. "
        ) * 3,
    }, "Task")

    # A disambiguated query must still be able to retrieve the same subject.
    assert web_research._matches_research_query(task_tv_source, "Task TV series")


def test_specific_single_entity_query_is_not_blocked():
    assert web_research._matches_research_query({
        "title": "OpenSSH security audit findings",
        "url": "https://www.openssh.com/security.html",
        "snippet": "OpenSSH security advisories and vulnerability information.",
    }, "OpenSSH")


def test_research_relevance_understands_common_ai_term_aliases():
    query = "latest NVIDIA AI news"
    assert web_research._matches_research_query({
        "title": "NVIDIA artificial intelligence platform announcement",
        "url": "https://example.com/nvidia-platform",
        "snippet": "New artificial intelligence systems for developers",
    }, query)
    assert web_research._matches_page_content({
        "title": "NVIDIA AI research",
        "url": "https://example.com/nvidia-ai",
        "page_text": (
            "NVIDIA announced a new artificial intelligence platform for developers. "
            "The platform includes model training tools, accelerated computing and "
            "software for building and deploying production AI applications. "
        ) * 3,
    }, query)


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
        return {
            **source, "fetch_status": "read",
            "page_text": ("The current AI market report reviews artificial intelligence market demand, "
                          "business adoption, pricing and competition across multiple sectors. " * 3)
        }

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


def test_actual_page_content_filter_rejects_irrelevant_pages_even_when_search_metadata_matches():
    query = "latest NVIDIA AI news"
    source = {
        "title": "NVIDIA AI news roundup",
        "url": "https://example.com/article",
        "page_text": ("Welcome to Microsoft account services. Sign in to manage your profile, "
                      "security settings, subscriptions and support options. " * 4),
    }
    assert not web_research._matches_page_content(source, query)


def test_actual_page_content_filter_accepts_readable_topical_article():
    source = {
        "title": "NVIDIA AI announcement",
        "url": "https://example.com/nvidia-ai",
        "page_text": ("NVIDIA announced new artificial intelligence infrastructure and AI software. "
                      "The company described its latest AI platform, developer tools and data-centre "
                      "systems for training and deploying AI models. " * 3),
    }
    assert web_research._matches_page_content(source, "latest NVIDIA AI news")


def test_search_and_read_rejects_youtube_and_search_portal_pages(monkeypatch):
    async def search(query, limit):
        return [
            {"title": "NVIDIA AI news", "url": "https://www.youtube.com/",
             "snippet": "NVIDIA AI latest news", "provider": "Bing RSS", "published": ""},
            {"title": "NVIDIA AI report", "url": "https://example.com/report",
             "snippet": "NVIDIA AI latest report", "provider": "Bing RSS", "published": ""},
        ]

    async def fetch(source):
        if "youtube.com" in source["url"]:
            return {**source, "fetch_status": "read",
                    "page_text": ("YouTube home page. Watch videos, music and live streams. "
                                  "Explore trending entertainment and creator content. " * 4)}
        return {**source, "fetch_status": "read",
                "page_text": ("NVIDIA published a new AI research report describing artificial "
                              "intelligence systems, model training and data-centre infrastructure. " * 3)}

    async def public_url(_url):
        return True

    monkeypatch.setattr(web_research, "_search_duckduckgo", search)
    monkeypatch.setattr(web_research, "_search_bing_rss", search)
    monkeypatch.setattr(web_research, "_search_google_news_rss", search)
    monkeypatch.setattr(web_research, "_is_public_url", public_url)
    monkeypatch.setattr(web_research, "_fetch_page", fetch)
    result = asyncio.run(web_research.search_and_read_web("latest NVIDIA AI news"))
    assert len(result["sources"]) == 1
    assert result["sources"][0]["url"] == "https://example.com/report"
    assert result["irrelevant_pages_rejected"] == 1


def test_search_and_read_fails_when_only_irrelevant_pages_open(monkeypatch):
    async def search(query, limit):
        return [{
            "title": "NVIDIA AI news",
            "url": "https://www.youtube.com/",
            "snippet": "NVIDIA AI latest news",
            "provider": "Bing RSS",
            "published": "",
        }]

    async def fetch(source):
        return {**source, "fetch_status": "read",
                "page_text": ("YouTube home page with videos, music and entertainment. " * 5)}

    async def public_url(_url):
        return True

    monkeypatch.setattr(web_research, "_search_duckduckgo", search)
    monkeypatch.setattr(web_research, "_search_bing_rss", search)
    monkeypatch.setattr(web_research, "_search_google_news_rss", search)
    monkeypatch.setattr(web_research, "_is_public_url", public_url)
    monkeypatch.setattr(web_research, "_fetch_page", fetch)
    with pytest.raises(web_research.WebResearchUnavailable, match="could not verify any relevant page content"):
        asyncio.run(web_research.search_and_read_web("latest NVIDIA AI news"))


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
        return {
            **source, "fetch_status": "read",
            "page_text": ("Current AI news coverage explains artificial intelligence research, "
                          "new model releases and the latest industry developments. " * 3)
        }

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


def test_six_source_failure_is_fully_attempted_and_diagnosed(monkeypatch, caplog):
    """Regression: six selected URLs must mean six fetch attempts, not four plus two phantom failures."""
    sources = [{
        "title": f"NVIDIA AI research announcement {index}",
        "url": f"https://research-example-{index}.org/nvidia-ai",
        "snippet": "NVIDIA artificial intelligence research announcement",
        "provider": "Bing RSS", "published": "",
    } for index in range(6)]
    fetched = []

    async def search(query, limit):
        return sources

    async def failed_fetch(source):
        fetched.append(source["url"])
        return {
            **source, "fetch_status": "website_blocked_or_access_restricted",
            "http_status": 403, "failure_reason": "website_blocked_or_access_restricted",
            "fetch_error": "HTTP 403; the website denied public retrieval.", "fetch_attempts": 1,
        }

    async def public_url(_url):
        return True

    async def provider_timeout(*args, **kwargs):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(web_research, "_search_bing_rss", search)
    monkeypatch.setattr(web_research, "_search_google_news_rss", provider_timeout)
    monkeypatch.setattr(web_research, "_search_duckduckgo", provider_timeout)
    monkeypatch.setattr(web_research, "_is_public_url", public_url)
    monkeypatch.setattr(web_research, "_fetch_page", failed_fetch)

    with caplog.at_level("INFO", logger="agentforge.web_research"):
        with pytest.raises(web_research.WebResearchUnavailable) as caught:
            asyncio.run(web_research.search_and_read_web("latest NVIDIA AI research", max_sources=6))

    diagnostics = caught.value.diagnostics
    assert len(fetched) == 6
    assert len(diagnostics["urls_discovered"]) == 6
    assert len(diagnostics["page_fetches"]) == 6
    assert all(item["http_status"] == 403 for item in diagnostics["page_fetches"])
    assert diagnostics["relevant_sources_verified"] == 0
    assert diagnostics["page_fetch_failures"] == 6
    assert "web_research_diagnostics" in caplog.text
    assert "DuckDuckGo" in caplog.text


@pytest.mark.parametrize(
    ("query", "page_text"),
    [
        ("NVIDIA AI research", "NVIDIA published artificial intelligence research describing new AI accelerator systems, model training infrastructure and developer software. " * 5),
        ("OpenAI company research", "OpenAI announced company research on artificial intelligence, its products, model development, safety evaluations and enterprise deployment. " * 5),
        ("latest public news about technology", "A public news report describes technology industry developments, company announcements, product updates and statements from the organizations involved. " * 5),
    ],
)
def test_page_verification_accepts_relevant_nvidia_openai_and_news_content(query, page_text):
    source = {"title": "Relevant public announcement", "url": "https://news-example.org/article", "page_text": page_text}
    assert web_research._matches_page_content(source, query)


def test_page_verification_rejects_login_wall_content():
    source = {
        "title": "NVIDIA AI results", "url": "https://example.org/login",
        "page_text": ("Sign in to continue. Enter your email address and password to access your account. " * 5),
    }
    assert not web_research._matches_page_content(source, "latest NVIDIA AI research")


def test_diagnostic_url_redacts_secret_query_parameters():
    value = web_research._diagnostic_url(
        "https://example.org/report?token=private-value&view=full&api_key=another-secret"
    )
    assert "private-value" not in value
    assert "another-secret" not in value
    assert "view=full" in value


def test_dns_resolution_failure_is_distinguished_from_private_address_block(monkeypatch):
    class LoopProxy:
        async def getaddrinfo(self, *args, **kwargs):
            raise OSError("Temporary failure in name resolution")

    async def immediate(awaitable, timeout):
        return await awaitable

    monkeypatch.setattr(asyncio, "get_running_loop", lambda: LoopProxy())
    monkeypatch.setattr(asyncio, "wait_for", immediate)
    allowed, reason, detail = asyncio.run(
        web_research._check_public_url("https://unresolvable.example/")
    )
    assert not allowed
    assert reason == "dns_error"
    assert "name resolution" in detail.lower()


def test_fetch_page_follows_redirect_and_records_final_url(monkeypatch):
    html = ("<html><head><title>Official NVIDIA AI report</title></head><body><main><article><h1>NVIDIA AI report</h1>"
            + "<p>NVIDIA describes artificial intelligence systems, AI model training, accelerated computing and developer tools. </p>" * 5
            + "</article></main></body></html>")

    class Response:
        def __init__(self, status, headers=None, body=b""):
            self.status_code = status
            self.headers = headers or {}
            self.encoding = "utf-8"
            self.body = body

        async def aiter_bytes(self):
            yield self.body

    class Stream:
        def __init__(self, response):
            self.response = response

        async def __aenter__(self):
            return self.response

        async def __aexit__(self, *args):
            return False

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url):
            if url == "https://example.org/start":
                return Stream(Response(302, {"location": "/article"}))
            return Stream(Response(200, {"content-type": "text/html; charset=utf-8"}, html.encode()))

    async def public(_url):
        return True, "", ""

    monkeypatch.setattr(web_research, "_check_public_url", public)
    monkeypatch.setattr(web_research.httpx, "AsyncClient", lambda **kwargs: Client())
    result = asyncio.run(web_research._fetch_page({
        "title": "NVIDIA AI", "url": "https://example.org/start", "provider": "test", "snippet": ""
    }))
    assert result["fetch_status"] == "read"
    assert result["http_status"] == 200
    assert result["url"] == "https://example.org/article"
    assert result["redirect_chain"] == ["https://example.org/article"]
    assert "NVIDIA" in result["page_text"]


def test_fetch_page_reports_blocked_status_without_claiming_read(monkeypatch):
    class Response:
        status_code = 403
        headers = {}

    class Stream:
        async def __aenter__(self):
            return Response()

        async def __aexit__(self, *args):
            return False

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            return Stream()

    async def public(_url):
        return True, "", ""

    monkeypatch.setattr(web_research, "_check_public_url", public)
    monkeypatch.setattr(web_research.httpx, "AsyncClient", lambda **kwargs: Client())
    result = asyncio.run(web_research._fetch_page({
        "title": "Public report", "url": "https://example.org/report", "provider": "test", "snippet": ""
    }))
    assert result["fetch_status"] == "website_blocked_or_access_restricted"
    assert result["http_status"] == 403
    assert "HTTP 403" in result["fetch_error"]


def test_fetch_page_retries_transient_http_status_then_reads_content(monkeypatch):
    html = ("<html><head><title>OpenAI company update</title></head><body><main><article>"
            + "<p>OpenAI announced artificial intelligence research, product and company updates for developers. </p>" * 5
            + "</article></main></body></html>")
    statuses = [503, 200]

    class Response:
        def __init__(self, status):
            self.status_code = status
            self.headers = {"content-type": "text/html; charset=utf-8"} if status == 200 else {}
            self.encoding = "utf-8"

        async def aiter_bytes(self):
            yield html.encode()

    class Stream:
        def __init__(self, response):
            self.response = response

        async def __aenter__(self):
            return self.response

        async def __aexit__(self, *args):
            return False

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url):
            return Stream(Response(statuses.pop(0)))

    async def public(_url):
        return True, "", ""

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(web_research, "_check_public_url", public)
    monkeypatch.setattr(web_research.httpx, "AsyncClient", lambda **kwargs: Client())
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    result = asyncio.run(web_research._fetch_page({
        "title": "OpenAI update", "url": "https://example.org/openai",
        "provider": "test", "snippet": "",
    }))
    assert result["fetch_status"] == "read"
    assert result["http_status"] == 200
    assert result["fetch_attempts"] == 2
    assert "OpenAI" in result["page_text"]



def test_research_http_502_preserves_only_safe_diagnostics(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    unsafe_diagnostics = {
        "request_id": "req-safe-123",
        "urls_discovered": [
            "https://example.org/a?api_key=SECRET-KEY",
            "http://192.168.1.10/internal",
            "https://example.net/c",
        ],
        "urls_opened": ["https://example.org/a?token=PRIVATE-TOKEN"],
        "relevant_sources_verified": 0,
        "page_fetches": [
            {"status": "website_blocked_or_access_restricted", "failure_reason": "website_blocked_or_access_restricted", "http_status": 403, "attempts": 1, "url": "https://example.org/a?token=PRIVATE-TOKEN"},
            {"status": "dns_error", "failure_reason": "dns_error", "http_status": None, "attempts": 0, "url": "http://192.168.1.10/internal"},
            {"status": "timeout", "failure_reason": "timeout", "http_status": 504, "attempts": 2, "headers": {"Authorization": "Bearer DO-NOT-LEAK"}},
        ],
        "providers": [
            {"provider": "DuckDuckGo", "status": "failed", "error": "timed out while requesting https://user:password@example.org/?api_key=SECRET-KEY"},
        ],
        "provider_errors": ["Authorization: Bearer DO-NOT-LEAK"],
        "request_headers": {"X-API-Key": "DO-NOT-LEAK"},
    }

    async def failed_research(*args, **kwargs):
        raise web_research.WebResearchUnavailable(
            "AgentForge found search results, but could not verify any relevant page content.",
            diagnostics=unsafe_diagnostics,
        )

    monkeypatch.setattr(main, "search_and_read_web", failed_research)
    monkeypatch.setattr(main, "secret_or_env", lambda *args: "")
    monkeypatch.setattr(main, "DB", tmp_path / "research-http-error.db")

    with TestClient(main.app) as client:
        login(client, monkeypatch)
        response = client.post("/api/v1/research/web", json={"query": "latest NVIDIA AI news"})
    assert response.status_code == 502
    body = response.json()
    assert body["detail"].startswith("AgentForge found search results")
    diagnostics = body["diagnostics"]
    assert diagnostics["request_id"] == "req-safe-123"
    assert diagnostics["urls_discovered"] == 3
    assert diagnostics["urls_attempted"] == 2
    assert diagnostics["urls_successfully_opened"] == 1
    assert diagnostics["urls_verified"] == 0
    assert diagnostics["failures"] == [
        {"category": "website_blocked_or_access_restricted", "http_status": 403},
        {"category": "dns_error", "http_status": None},
        {"category": "timeout", "http_status": 504},
    ]
    assert diagnostics["provider_failures"] == [{"provider": "DuckDuckGo", "category": "timeout"}]
    serialized = response.text
    for forbidden in ("SECRET-KEY", "PRIVATE-TOKEN", "192.168.1.10", "DO-NOT-LEAK", "password@example.org", "Authorization"):
        assert forbidden not in serialized


def test_internal_research_failure_returns_dict_for_operator(monkeypatch):
    diagnostics = {"request_id": "operator-req-123", "urls_discovered": [], "page_fetches": []}

    async def failed_search(*args, **kwargs):
        raise web_research.WebResearchUnavailable(
            "Research sources could not be verified.", diagnostics=diagnostics
        )

    monkeypatch.setattr(main, "search_and_read_web", failed_search)
    monkeypatch.setattr(main, "secret_or_env", lambda *args: "")
    result = asyncio.run(main.run_web_research("latest AI security news", agent="research"))

    assert isinstance(result, dict)
    assert result["kind"] == "error"
    assert result["message"] == "Research sources could not be verified."
    assert result["diagnostics"]["request_id"] == "operator-req-123"
    assert not isinstance(result, main.JSONResponse)


def test_operator_ask_returns_readable_message_when_research_fails(monkeypatch):
    async def failed_run(*args, **kwargs):
        return {
            "kind": "error",
            "message": "Research sources could not be verified.",
            "diagnostics": {"request_id": "operator-req-456"},
        }

    monkeypatch.setattr(main, "run_web_research", failed_run)
    monkeypatch.setattr(main, "requires_live_web", lambda *args: True)
    result = asyncio.run(main.ask("research", "Find current AI security news"))
    assert "Live-source status: unavailable" in result
    assert "no live facts or citations have been verified" in result
