"""Live web research for AgentForge.

Searches several independent providers when configured, then fetches public result pages
with bounded retries, strict timeouts, redirect checks and response-size limits. Website
content is untrusted evidence; callers must never treat it as instructions.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import xml.etree.ElementTree as ET
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse

import httpx


USER_AGENT = "AgentForgeResearch/1.0 (+https://agentforge-omonux.onrender.com)"
MAX_QUERY_LENGTH = 1200
MAX_PAGE_BYTES = 1_200_000
MAX_PAGE_CHARS = 6500
TRANSIENT_STATUSES = {408, 425, 429, 500, 502, 503, 504}


class WebResearchUnavailable(RuntimeError):
    """Raised when no web source could be reached successfully."""


def is_web_research_request(message: str) -> bool:
    """Detect requests where an answer needs current public-web evidence."""
    text = (message or "").strip().lower()
    if not text:
        return False
    explicit_web = re.search(
        r"\b(search (?:the )?web|browse (?:the )?web|look (?:this )?up online|"
        r"go to (?:the )?website|visit (?:the )?website|open (?:this )?url|"
        r"check (?:this )?website|web research|online research|find sources|"
        r"cite sources|with (?:web )?citations)\b",
        text,
    )
    research_verbs = re.search(
        r"\b(research|investigate|look into|compare|benchmark|verify|fact[- ]check|"
        r"find current|find latest|latest information|up[- ]to[- ]date|current information|"
        r"latest|today|current|currently|recent developments|this week|this month|as of|"
        r"real[- ]time|breaking news|market price|competitor pricing|current price|"
        r"exchange rate|availability|release notes|latest version|new regulations)\b",
        text,
    )
    url_present = bool(re.search(r"https?://[^\s<>]+", text))
    return bool(explicit_web or research_verbs or url_present)


def is_explicit_web_request(message: str) -> bool:
    """Strong browse directive for non-research specialists; avoids duplicate orchestrator searches."""
    text = (message or "").strip().lower()
    return bool(
        re.search(
            r"\b(search (?:the )?web|browse (?:the )?web|search online|look (?:this )?up online|"
            r"visit (?:this )?website|go to (?:this )?website|open (?:this )?url|"
            r"read (?:this )?website|check (?:this )?website|fetch (?:this )?page|"
            r"open this link|use online sources|use web sources)\b",
            text,
        )
        or re.search(r"https?://[^\s<>]+", text)
    )


def requires_live_web(agent: str, message: str) -> bool:
    """Research always uses sources when relevant; other specialists browse only on explicit request."""
    if agent == "research":
        return is_web_research_request(message)
    return is_explicit_web_request(message)


def _valid_http_url(value: str) -> str | None:
    try:
        parsed = urlparse((value or "").strip())
        if parsed.scheme.lower() not in ("http", "https"):
            return None
        if not parsed.hostname or parsed.username or parsed.password:
            return None
        if parsed.port not in (None, 80, 443):
            return None
        if parsed.hostname.lower().endswith((".localhost", ".local", ".internal")):
            return None
        if parsed.hostname.lower() in ("localhost", "metadata.google.internal"):
            return None
        try:
            address = ipaddress.ip_address(parsed.hostname)
            if not address.is_global:
                return None
        except ValueError:
            pass
        # Drop fragments; they are not sent to the server.
        return urlunparse(parsed._replace(fragment=""))
    except (TypeError, ValueError):
        return None


async def _is_public_url(value: str) -> bool:
    """Reject local/private destinations before making outbound HTTP requests."""
    safe = _valid_http_url(value)
    if not safe:
        return False
    parsed = urlparse(safe)
    host = parsed.hostname or ""
    try:
        literal = ipaddress.ip_address(host)
        return literal.is_global
    except ValueError:
        pass
    try:
        loop = asyncio.get_running_loop()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        records = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
            timeout=2.5,
        )
        addresses = {record[4][0] for record in records}
        return bool(addresses) and all(ipaddress.ip_address(address).is_global for address in addresses)
    except (OSError, asyncio.TimeoutError, ValueError):
        return False


async def _request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout_seconds: float = 8.0,
) -> httpx.Response:
    last_error: Exception | None = None
    timeout = httpx.Timeout(timeout_seconds, connect=min(3.0, timeout_seconds), pool=3.0)
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                headers={"User-Agent": USER_AGENT, **(headers or {})},
            ) as client:
                response = await client.request(method, url, params=params, json=json_body)
            if response.status_code in TRANSIENT_STATUSES and attempt == 0:
                await asyncio.sleep(0.35)
                continue
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in TRANSIENT_STATUSES and attempt == 0:
                last_error = exc
                await asyncio.sleep(0.35)
                continue
            raise RuntimeError(f"HTTP {status}") from exc
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RequestError) as exc:
            last_error = exc
            if attempt == 0:
                await asyncio.sleep(0.25)
                continue
            break
    if isinstance(last_error, httpx.TimeoutException):
        raise RuntimeError("request timed out after one retry") from last_error
    raise RuntimeError("network request failed after one retry") from last_error


_SEARCH_PORTAL_HOSTS = {
    "google.com", "www.google.com", "google.co.uk", "google.ca", "google.com.ng",
    "bing.com", "www.bing.com", "search.yahoo.com", "yahoo.com",
    "duckduckgo.com", "html.duckduckgo.com", "search.brave.com",
}


def _is_search_portal_url(value: str) -> bool:
    """Search-engine homepages are not research evidence."""
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    return host in _SEARCH_PORTAL_HOSTS and parsed.path.rstrip("/") in ("", "/") or (
        host in _SEARCH_PORTAL_HOSTS and parsed.path.lower().startswith(("/xhtml", "/web"))
    )


def _matches_research_query(source: dict[str, str], query: str) -> bool:
    """Require meaningful query coverage; a generic word like 'AI' is not enough."""
    if _is_search_portal_url(source.get("url", "")):
        return False
    ignored = {
        "about", "after", "also", "from", "have", "into", "latest", "news",
        "today", "what", "when", "where", "which", "with", "this", "that",
        "current", "currently", "recent", "research", "search", "find", "the",
        "and", "for", "how", "are", "was", "were", "will", "your", "please",
        "give", "report", "information", "updates", "update",
    }
    terms = {
        token.lower() for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9.+-]{1,}", query)
        if token.lower() not in ignored
    }
    if not terms:
        return True
    haystack = " ".join((
        source.get("title", ""), source.get("snippet", ""), source.get("url", "")
    )).lower()
    # Match common domain abbreviations to their written-out forms. Search
    # metadata and article bodies frequently alternate between these forms;
    # treating them as separate concepts caused relevant pages to be dropped.
    aliases = {
        "ai": (r"\\bai\\b", r"\\bartificial intelligence\\b"),
        "llm": (r"\\bllm\\b", r"\\blarge language models?\\b"),
        "genai": (r"\\bgen ?ai\\b", r"\\bgenerative artificial intelligence\\b"),
        "ml": (r"\\bml\\b", r"\\bmachine learning\\b"),
    }
    def term_is_present(term: str) -> bool:
        patterns = aliases.get(term, (r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])",))
        return any(re.search(pattern, haystack) for pattern in patterns)

    matched = {term for term in terms if term_is_present(term)}
    # Multi-concept queries must match at least two distinct concepts. This
    # prevents unrelated pages mentioning only a broad term (for example AI).
    required = 1 if len(terms) == 1 else 2
    return len(matched) >= required


def _clean_result(provider: str, item: dict[str, Any]) -> dict[str, str] | None:
    title = str(item.get("title") or "").strip()
    url = _valid_http_url(str(item.get("url") or item.get("link") or ""))
    if not title or not url:
        return None
    snippet = str(
        item.get("content") or item.get("description") or item.get("snippet") or ""
    ).strip()
    published = str(
        item.get("published_date") or item.get("page_age") or item.get("date") or ""
    ).strip()
    return {
        "title": title[:240],
        "url": url,
        "snippet": snippet[:1800],
        "provider": provider,
        "published": published[:100],
    }


async def _search_tavily(query: str, api_key: str, limit: int) -> list[dict[str, str]]:
    response = await _request(
        "POST",
        "https://api.tavily.com/search",
        headers={"Authorization": "Bearer " + api_key},
        json_body={
            "query": query,
            "search_depth": "basic",
            "topic": "general",
            "max_results": limit,
            "include_answer": False,
            "include_raw_content": False,
        },
    )
    data = response.json()
    return [
        clean for item in data.get("results", [])
        if isinstance(item, dict)
        for clean in [_clean_result("Tavily", item)]
        if clean
    ]


async def _search_brave(query: str, api_key: str, limit: int) -> list[dict[str, str]]:
    response = await _request(
        "GET",
        "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        params={"q": query, "count": limit, "safesearch": "moderate"},
    )
    data = response.json()
    web = data.get("web") if isinstance(data, dict) else {}
    results = web.get("results", []) if isinstance(web, dict) else []
    return [
        clean for item in results
        if isinstance(item, dict)
        for clean in [_clean_result("Brave Search", {
            "title": item.get("title"),
            "url": item.get("url"),
            "description": item.get("description"),
            "page_age": item.get("page_age"),
        })]
        if clean
    ]


async def _search_serper(query: str, api_key: str, limit: int) -> list[dict[str, str]]:
    response = await _request(
        "POST",
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Accept": "application/json"},
        json_body={"q": query, "num": limit},
    )
    data = response.json()
    return [
        clean for item in data.get("organic", [])
        if isinstance(item, dict)
        for clean in [_clean_result("Serper", {
            "title": item.get("title"),
            "link": item.get("link"),
            "snippet": item.get("snippet"),
            "date": item.get("date"),
        })]
        if clean
    ]


class _DuckDuckGoParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._anchor_type: str | None = None
        self._anchor: dict[str, str] | None = None
        self._last_result: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = dict(attrs)
        classes = (attrs_map.get("class") or "").split()
        if tag == "a" and "result__a" in classes:
            self._anchor_type = "title"
            self._anchor = {"title": "", "url": attrs_map.get("href") or "", "snippet": ""}
        elif tag == "a" and "result__snippet" in classes:
            self._anchor_type = "snippet"
            self._anchor = {"title": "", "url": "", "snippet": ""}

    def handle_data(self, data: str) -> None:
        if self._anchor is None or self._anchor_type is None:
            return
        if self._anchor_type == "title":
            self._anchor["title"] += data
        else:
            self._anchor["snippet"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._anchor is None or self._anchor_type is None:
            return
        if self._anchor_type == "title":
            raw_url = self._anchor.get("url", "")
            parsed = urlparse(raw_url)
            if parsed.netloc.endswith("duckduckgo.com"):
                wrapped = parse_qs(parsed.query).get("uddg", [])
                if wrapped:
                    raw_url = wrapped[0]
            elif raw_url.startswith("//"):
                raw_url = "https:" + raw_url
            self._anchor["url"] = raw_url
            self.results.append(self._anchor)
            self._last_result = len(self.results) - 1
        elif self._last_result is not None:
            self.results[self._last_result]["snippet"] = self._anchor.get("snippet", "")
        self._anchor = None
        self._anchor_type = None


async def _search_rss(provider: str, endpoint: str, query: str, limit: int, *, params: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Read public RSS search results as a no-key fallback independent of DuckDuckGo."""
    response = await _request(
        "GET",
        endpoint,
        params={**(params or {}), "q": query},
        headers={"Accept": "application/rss+xml,application/xml,text/xml"},
        timeout_seconds=7.0,
    )
    try:
        root = ET.fromstring(response.text)
    except ET.ParseError as exc:
        raise RuntimeError("provider returned invalid RSS/XML") from exc
    results: list[dict[str, str]] = []
    for item in root.findall(".//item")[: max(1, limit * 2)]:
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        snippet = (item.findtext("description") or "").strip()
        published = (item.findtext("pubDate") or "").strip()
        clean = _clean_result(provider, {
            "title": title,
            "url": url,
            "description": snippet,
            "date": published,
        })
        if clean:
            results.append(clean)
        if len(results) >= limit:
            break
    return results


async def _search_bing_rss(query: str, limit: int) -> list[dict[str, str]]:
    return await _search_rss(
        "Bing RSS",
        "https://www.bing.com/search",
        query,
        limit,
        params={"format": "rss"},
    )


async def _search_google_news_rss(query: str, limit: int) -> list[dict[str, str]]:
    return await _search_rss(
        "Google News RSS",
        "https://news.google.com/rss/search",
        query,
        limit,
        params={"hl": "en-US", "gl": "US", "ceid": "US:en"},
    )


async def _search_duckduckgo(query: str, limit: int) -> list[dict[str, str]]:
    response = await _request(
        "GET",
        "https://html.duckduckgo.com/html/",
        params={"q": query},
        headers={"Accept": "text/html"},
        timeout_seconds=7.0,
    )
    parser = _DuckDuckGoParser()
    parser.feed(response.text)
    results = []
    for item in parser.results:
        clean = _clean_result("DuckDuckGo", item)
        if clean:
            results.append(clean)
        if len(results) >= limit:
            break
    return results


class _PageTextParser(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self.skip_depth = 0
        self.title_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
        elif tag == "title":
            self.title_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
        elif tag == "title" and self.title_depth:
            self.title_depth -= 1
        elif tag in {"p", "div", "li", "h1", "h2", "h3", "br", "section"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        value = " ".join(data.split())
        if not value:
            return
        if self.title_depth:
            self.title_parts.append(value)
        elif not self.skip_depth:
            self.parts.append(value)


def _matches_page_content(source: dict[str, str], query: str) -> bool:
    """Accept a page only when its extracted main content is readable and topical.

    Search snippets and URLs are discovery hints, not evidence. Re-check the
    actual extracted page body so generic portals, login pages and unrelated
    pages cannot enter the synthesis prompt.
    """
    page_text = " ".join((source.get("page_text") or "").split())
    if len(page_text) < 180:
        return False
    return _matches_research_query(
        {"title": "", "snippet": page_text, "url": ""},
        query,
    )


async def _fetch_page(source: dict[str, str]) -> dict[str, str]:
    current = source["url"]
    for redirect in range(4):
        if not await _is_public_url(current):
            return {**source, "fetch_status": "blocked_non_public_destination"}
        try:
            timeout = httpx.Timeout(7.0, connect=3.0, pool=3.0)
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
                },
            ) as client:
                async with client.stream("GET", current) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location or redirect == 3:
                            return {**source, "fetch_status": "redirect_limit"}
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        return {**source, "fetch_status": f"page_http_{response.status_code}"}
                    media_type = response.headers.get("content-type", "").split(";")[0].lower()
                    if media_type not in (
                        "text/html", "application/xhtml+xml", "text/plain", "application/xml", "text/xml"
                    ):
                        return {**source, "fetch_status": "unsupported_content_type"}
                    declared = response.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > MAX_PAGE_BYTES:
                        return {**source, "fetch_status": "page_too_large"}
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_PAGE_BYTES:
                            break
                        chunks.append(chunk)
                    body = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")
            if media_type == "text/plain":
                title = source["title"]
                text = body
            else:
                parser = _PageTextParser()
                parser.feed(body)
                title = " ".join(parser.title_parts).strip() or source["title"]
                text = " ".join(" ".join(parser.parts).split())
            return {
                **source,
                "title": title[:240],
                "url": current,
                "page_text": unescape(text[:MAX_PAGE_CHARS]),
                "fetch_status": "read",
            }
        except (httpx.HTTPError, UnicodeError, ValueError, RuntimeError):
            return {**source, "fetch_status": "fetch_failed"}
    return {**source, "fetch_status": "redirect_limit"}


async def search_and_read_web(
    query: str,
    *,
    tavily_api_key: str = "",
    brave_search_api_key: str = "",
    serper_api_key: str = "",
    urls: list[str] | None = None,
    max_sources: int = 6,
) -> dict[str, Any]:
    """Search configured sources concurrently, fall back to DDG, and read public pages."""
    query = " ".join((query or "").split())[:MAX_QUERY_LENGTH]
    if not query and not urls:
        raise ValueError("Enter a research question or at least one public website URL.")
    max_sources = max(1, min(int(max_sources), 8))

    search_jobs = []
    if tavily_api_key:
        search_jobs.append(("Tavily", _search_tavily(query, tavily_api_key, max_sources)))
    if brave_search_api_key:
        search_jobs.append(("Brave Search", _search_brave(query, brave_search_api_key, max_sources)))
    if serper_api_key:
        search_jobs.append(("Serper", _search_serper(query, serper_api_key, max_sources)))
    if query:
        # Keep independent no-key sources in the pool. A blocked or slow DDG
        # endpoint must not prevent Bing/Google RSS from returning evidence.
        search_jobs.extend([
            ("Bing RSS", _search_bing_rss(query, max_sources)),
            ("Google News RSS", _search_google_news_rss(query, max_sources)),
            ("DuckDuckGo", _search_duckduckgo(query, max_sources)),
        ])

    outcomes = await asyncio.gather(
        *(asyncio.wait_for(job, timeout=10.0) for _, job in search_jobs),
        return_exceptions=True,
    )
    combined: list[dict[str, str]] = []
    errors: list[str] = []
    providers_used: list[str] = []
    for (provider, _), outcome in zip(search_jobs, outcomes):
        if isinstance(outcome, BaseException):
            if isinstance(outcome, asyncio.TimeoutError):
                errors.append(f"{provider}: timed out")
            else:
                detail = str(outcome)
                errors.append(f"{provider}: {detail[:100] or 'unavailable'}")
            continue
        if outcome:
            providers_used.append(provider)
            combined.extend(outcome)

    for url in (urls or [])[:3]:
        safe_url = _valid_http_url(url)
        if safe_url:
            combined.insert(0, {
                "title": urlparse(safe_url).netloc,
                "url": safe_url,
                "snippet": "User-supplied public website URL.",
                "provider": "Direct website",
                "published": "",
            })

    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for source in combined:
        if not _matches_research_query(source, query):
            continue
        url = source["url"]
        canonical = url.lower().rstrip("/")
        if canonical in seen:
            continue
        seen.add(canonical)
        unique.append(source)
        if len(unique) >= max_sources:
            break

    if not unique:
        reason = "; ".join(errors[:3]) if errors else "search providers returned no results"
        raise WebResearchUnavailable(
            "AgentForge could not retrieve live web results (" + reason + "). "
            "Check the server's outbound network or connect a search provider in Connect API."
        )

    # Do not display or fetch result URLs that resolve to localhost, private,
    # link-local, reserved or otherwise non-public network destinations.
    public_flags = await asyncio.gather(
        *(_is_public_url(source["url"]) for source in unique),
        return_exceptions=True,
    )
    unique = [
        source for source, allowed in zip(unique, public_flags)
        if allowed is True
    ]
    if not unique:
        raise WebResearchUnavailable(
            "Search providers returned no publicly reachable website URLs. "
            "Private and internal network destinations are blocked."
        )

    pages = await asyncio.gather(
        *(_fetch_page(source) for source in unique[: min(4, len(unique))]),
        return_exceptions=True,
    )
    enriched: list[dict[str, str]] = []
    page_failures = 0
    irrelevant_pages = 0
    for index, source in enumerate(unique):
        if index < len(pages) and isinstance(pages[index], dict):
            page = pages[index]
        else:
            page = {**source, "fetch_status": "not_fetched"}
        if page.get("fetch_status") != "read":
            page_failures += 1
            continue
        if not _matches_page_content(page, query):
            irrelevant_pages += 1
            page_failures += 1
            continue
        enriched.append(page)

    if not enriched:
        detail = (
            f" Opened pages were irrelevant or contained too little readable text ({irrelevant_pages} rejected)."
            if irrelevant_pages else
            f" Search results could not be read ({page_failures} page fetch failures)."
        )
        provider_note = "; ".join(errors[:3])
        if provider_note:
            detail += " Provider issues: " + provider_note + "."
        raise WebResearchUnavailable(
            "AgentForge found search results, but could not verify any relevant page content for this research question."
            + detail
        )

    public_sources = [
        {
            "id": index + 1,
            "title": item["title"],
            "url": item["url"],
            "provider": item["provider"],
            "published": item.get("published", ""),
            "snippet": item.get("snippet", "")[:1000],
            "fetch_status": item.get("fetch_status", "not_fetched"),
            "page_text": item.get("page_text", "")[:MAX_PAGE_CHARS],
        }
        for index, item in enumerate(enriched)
    ]
    return {
        "query": query,
        "sources": public_sources,
        "providers_used": providers_used,
        "provider_errors": errors[:5],
        "pages_read": sum(1 for item in public_sources if item["fetch_status"] == "read"),
        "page_fetch_failures": page_failures,
        "irrelevant_pages_rejected": irrelevant_pages,
    }


def format_source_list(sources: list[dict[str, Any]]) -> str:
    lines = ["Sources retrieved:"]
    for source in sources:
        date = f" · {source['published']}" if source.get("published") else ""
        lines.append(
            f"[{source['id']}] {source['title']}{date}\n{source['url']} "
            f"(via {source['provider']}; {source['fetch_status']})"
        )
    return "\n".join(lines)
