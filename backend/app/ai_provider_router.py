"""Resilient routing for independently configured OpenAI-compatible chat providers.

Failover is deliberately bounded: each request tries the primary once and then,
only for transient failures, the configured backup once. Cooldowns prevent
repeated calls to a provider that is throttling or unavailable.
"""
from __future__ import annotations

import asyncio
import time
import weakref
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException


@dataclass(frozen=True)
class Provider:
    label: str
    base_url: str
    api_key: str
    model: str

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    @property
    def endpoint(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"

    @property
    def safe_name(self) -> str:
        host = urlparse(self.base_url).hostname or "custom endpoint"
        return f"{self.label} ({host})"


@dataclass
class ProviderState:
    cooldown_until: float = 0.0
    last_result: str = "not used"
    last_error: str | None = None


_states: dict[str, ProviderState] = {}
_state_lock = asyncio.Lock()
# Reuse keep-alive connections instead of opening a fresh TCP/TLS connection
# for every AI call. Keep clients scoped to their event loop (also test-safe).
_clients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


async def _get_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(
                max_connections=40,
                max_keepalive_connections=20,
                keepalive_expiry=30.0,
            ),
            timeout=httpx.Timeout(45.0, connect=8.0),
        )
        _clients[loop] = client
    return client


async def close_client() -> None:
    """Close the current app event loop's pooled HTTP client at shutdown."""
    loop = asyncio.get_running_loop()
    client = _clients.pop(loop, None)
    if client is not None and not client.is_closed:
        await client.aclose()


class ProviderFailure(Exception):
    def __init__(self, provider: Provider, message: str, retryable: bool, cooldown_seconds: int = 0):
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.retryable = retryable
        self.cooldown_seconds = cooldown_seconds


def _state_key(provider: Provider) -> str:
    # Endpoint only: never retain or log credentials.
    return provider.base_url.rstrip("/").lower()


async def _request(provider: Provider, messages: list[dict], temperature: float, timeout: float) -> str:
    try:
        client = await _get_client()
        response = await client.post(
            provider.endpoint,
            headers={"Authorization": "Bearer " + provider.api_key},
            json={"model": provider.model, "temperature": temperature, "messages": messages},
            timeout=timeout,
        )
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        raise ProviderFailure(provider, "request timed out or the provider could not be reached", True, 20) from exc
    except httpx.RequestError as exc:
        raise ProviderFailure(provider, "network request failed", True, 20) from exc

    if response.status_code >= 400:
        code = None
        try:
            payload = response.json()
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            if isinstance(error, dict):
                code = error.get("code") or error.get("type")
        except (ValueError, TypeError):
            pass
        status = response.status_code
        retryable = status == 429 or status == 408 or status >= 500
        cooldown = 60 if status == 429 else (20 if status >= 500 or status == 408 else 0)
        if status == 429 and code == "insufficient_quota":
            message = "provider quota or billing limit is exhausted"
        elif status == 429:
            message = "provider rate limit reached"
        elif status == 401:
            message = "provider rejected the API key (401)"
        elif status == 403:
            message = "provider denied access (403)"
        elif status == 404:
            message = "provider model or endpoint was not found (404)"
        elif status >= 500:
            message = f"provider returned a temporary server error ({status})"
        else:
            message = f"provider rejected the request ({status})"
        raise ProviderFailure(provider, message, retryable, cooldown)

    try:
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ProviderFailure(provider, "provider returned an unsupported chat-completion response", True, 20) from exc
    if not isinstance(content, str) or not content.strip():
        raise ProviderFailure(provider, "provider returned an empty chat-completion response", True, 20)
    return content.strip()


async def _set_result(provider: Provider, result: str, error: str | None = None, cooldown: int = 0) -> None:
    async with _state_lock:
        state = _states.setdefault(_state_key(provider), ProviderState())
        state.last_result = result
        state.last_error = error
        if cooldown:
            state.cooldown_until = max(state.cooldown_until, time.monotonic() + cooldown)


async def complete(primary: Provider, backup: Provider | None, messages: list[dict],
                   temperature: float = 0.3, timeout: float = 90) -> tuple[str, str]:
    if not primary.configured:
        raise HTTPException(503, "Primary AI provider is not configured. Open Connect API and add its key, base URL and model.")

    providers = [primary]
    if backup and backup.configured:
        primary_host = (urlparse(primary.base_url).hostname or "").lower()
        backup_host = (urlparse(backup.base_url).hostname or "").lower()
        if primary_host and backup_host and primary_host != backup_host:
            providers.append(backup)

    async with _state_lock:
        cooldowns = { _state_key(p): _states.get(_state_key(p), ProviderState()).cooldown_until for p in providers }

    first_error: ProviderFailure | None = None
    for index, provider in enumerate(providers):
        is_backup = index > 0
        remaining = cooldowns.get(_state_key(provider), 0.0) - time.monotonic()
        if remaining > 0:
            if not is_backup:
                first_error = ProviderFailure(provider, f"provider is cooling down for about {int(remaining) + 1}s", True, 0)
                if len(providers) > 1:
                    continue
                raise HTTPException(502, f"{provider.label}: {first_error.message}; configure an independent backup provider to keep requests available.")
            if is_backup:
                raise HTTPException(502, f"Primary {first_error.message if first_error else 'provider unavailable'}; backup is cooling down for about {int(remaining) + 1}s.")

        if is_backup and first_error and not first_error.retryable:
            break
        try:
            answer = await _request(provider, messages, temperature, timeout)
            result = "backup answered after primary provider failure" if is_backup else "primary answered"
            await _set_result(provider, result)
            if is_backup and first_error:
                await _set_result(first_error.provider, "primary failed; backup used", first_error.message, first_error.cooldown_seconds)
            return answer, provider.safe_name
        except ProviderFailure as exc:
            await _set_result(provider, "request failed", exc.message, exc.cooldown_seconds)
            if index == 0:
                first_error = exc
                if not exc.retryable or len(providers) == 1:
                    raise HTTPException(502, f"{provider.label}: {exc.message}.")
                continue
            raise HTTPException(502, f"Primary provider failed ({first_error.message}); backup provider also failed ({exc.message}).")

    if first_error:
        raise HTTPException(502, f"{primary.label}: {first_error.message}.")
    raise HTTPException(502, "No configured AI provider could answer the request.")


async def probe(provider: Provider, prompt: str = "Reply with exactly: AgentForge connection successful.",
                timeout: float = 45) -> str:
    if not provider.configured:
        raise HTTPException(409, f"Configure the {provider.label.lower()} API key, base URL and model first.")
    try:
        answer = await _request(provider, [{"role": "user", "content": prompt}], 0, timeout)
        await _set_result(provider, "connection test passed")
        return answer
    except ProviderFailure as exc:
        await _set_result(provider, "connection test failed", exc.message, exc.cooldown_seconds)
        raise HTTPException(502, f"{provider.label}: {exc.message}.")


def status(primary: Provider, backup: Provider | None) -> dict:
    now = time.monotonic()
    def describe(provider: Provider | None):
        if not provider:
            return {"configured": False, "provider": None, "cooldown_seconds": 0, "last_result": "not configured"}
        state = _states.get(_state_key(provider), ProviderState())
        host = urlparse(provider.base_url).hostname if provider.base_url else None
        return {
            "configured": provider.configured,
            "provider": f"{provider.label} ({host})" if host else provider.label,
            "model": provider.model or None,
            "cooldown_seconds": max(0, int(state.cooldown_until - now)),
            "last_result": state.last_result,
            "last_error": state.last_error,
        }
    primary_info = describe(primary)
    backup_info = describe(backup)
    return {
        "primary": primary_info,
        "backup": backup_info,
        "failover_enabled": bool(backup and backup.configured and primary.base_url and backup.base_url and
                                 (urlparse(primary.base_url).hostname or "").lower() != (urlparse(backup.base_url).hostname or "").lower()),
        "policy": "Backup is attempted once only after a transient primary failure; throttled providers cool down for 60 seconds.",
    }
