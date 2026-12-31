import asyncio

import httpx
import pytest

from app import condor_integration


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.headers = {"content-type": "application/json"}

    def json(self):
        return self._payload


class FakeAsyncClient:
    responses = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url):
        return self.responses.pop(0)


def test_condor_status_is_not_configured(monkeypatch):
    for key in ("HUMMINGBOT_API_BASE_URL", "HUMMINGBOT_API_USERNAME", "HUMMINGBOT_API_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    result = asyncio.run(condor_integration.condor_integration_status())
    assert result["configured"] is False
    assert result["hummingbot_api"]["status"] == "not_configured"
    assert result["condor_runtime"]["status"] == "not_verified"


def test_condor_status_reports_read_only_api_health(monkeypatch):
    monkeypatch.setenv("HUMMINGBOT_API_BASE_URL", "http://hummingbot-api:8000")
    monkeypatch.setenv("HUMMINGBOT_API_USERNAME", "test-user")
    monkeypatch.setenv("HUMMINGBOT_API_PASSWORD", "test-password")
    FakeAsyncClient.responses = [
        FakeResponse(payload={"name": "Hummingbot API", "version": "1.2.3", "status": "ok"}),
        FakeResponse(payload=["master_account"]),
        FakeResponse(payload=["binance", "coinbase"]),
    ]
    monkeypatch.setattr(condor_integration.httpx, "AsyncClient", FakeAsyncClient)

    result = asyncio.run(condor_integration.condor_integration_status())

    assert result["hummingbot_api"]["status"] == "online"
    assert result["hummingbot_api"]["accounts_count"] == 1
    assert result["hummingbot_api"]["connectors_count"] == 2
    assert result["condor_runtime"]["status"] == "not_verified"
    assert "orders" not in result["capabilities"]


def test_condor_status_reports_authentication_failure(monkeypatch):
    monkeypatch.setenv("HUMMINGBOT_API_BASE_URL", "https://api.example.test")
    monkeypatch.setenv("HUMMINGBOT_API_USERNAME", "test-user")
    monkeypatch.setenv("HUMMINGBOT_API_PASSWORD", "test-password")
    FakeAsyncClient.responses = [FakeResponse(status_code=401)]
    monkeypatch.setattr(condor_integration.httpx, "AsyncClient", FakeAsyncClient)

    result = asyncio.run(condor_integration.condor_integration_status())

    assert result["hummingbot_api"]["status"] == "authentication_failed"
    assert result["condor_runtime"]["status"] == "not_verified"


def test_condor_status_rejects_invalid_url(monkeypatch):
    monkeypatch.setenv("HUMMINGBOT_API_BASE_URL", "file:///etc/passwd")
    monkeypatch.setenv("HUMMINGBOT_API_USERNAME", "test-user")
    monkeypatch.setenv("HUMMINGBOT_API_PASSWORD", "test-password")

    result = asyncio.run(condor_integration.condor_integration_status())

    assert result["hummingbot_api"]["status"] == "invalid_configuration"
