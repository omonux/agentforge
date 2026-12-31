"""Regression checks for fail-closed AI council vote validation."""
import json
import asyncio

import pytest

from app.omonux_council import (
    _failure_category, _is_retryable, _parse_vote, _retry_delay_seconds,
    run_council, summarize_votes,
)


def valid_vote():
    return {"stance": "BUY", "confidence": 70, "reason": "Observed trend supports entry",
            "evidence": ["EMA 9 above EMA 21"], "veto": False}


def test_valid_vote_is_accepted():
    vote = _parse_vote(json.dumps(valid_vote()), "trend", "Trend Analyst")
    assert vote["status"] == "completed"
    assert vote["veto"] is False


@pytest.mark.parametrize("change", [
    {"stance": None}, {"stance": "buy"}, {"confidence": 101},
    {"confidence": -1}, {"confidence": "90"}, {"confidence": True},
    {"reason": ""}, {"reason": None}, {"evidence": "not a list"},
    {"evidence": [None]}, {"veto": "false"}, {"veto": 0},
])
def test_invalid_vote_rejected(change):
    vote = valid_vote()
    vote.update(change)
    with pytest.raises(ValueError):
        _parse_vote(json.dumps(vote), "trend", "Trend Analyst")


@pytest.mark.parametrize("missing", ["stance", "confidence", "reason", "evidence", "veto"])
def test_missing_required_vote_field_rejected(missing):
    vote = valid_vote()
    del vote[missing]
    with pytest.raises(ValueError):
        _parse_vote(json.dumps(vote), "trend", "Trend Analyst")


def test_council_accepts_optional_timeframes_without_name_error():
    with pytest.raises(ValueError, match="at least 40"):
        asyncio.run(run_council("BTCUSDT", "30m", [], {}, "https://example.invalid",
                                "placeholder", "test-model", multi_timeframe_candles={}))


class _FakeCouncilResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": json.dumps(valid_vote())}}]}


class _FakeCouncilClient:
    instances = []

    def __init__(self, timeout):
        self.active = 0
        self.max_active = 0
        self.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, *args, **kwargs):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.02)
            return _FakeCouncilResponse()
        finally:
            self.active -= 1


def test_all_twelve_specialists_can_complete_with_bounded_parallelism(monkeypatch):
    from app import omonux_council

    _FakeCouncilClient.instances.clear()
    monkeypatch.setattr(omonux_council.httpx, "AsyncClient", _FakeCouncilClient)
    candles = [
        {"time": index, "open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000}
        for index in range(50)
    ]
    result = asyncio.run(
        run_council(
            "BTCUSDT", "30m", candles, {"side": "BUY"},
            "https://provider.example/v1", "test-key", "test-model",
            multi_timeframe_candles={"30m": candles, "1h": candles},
        )
    )

    assert result["completed_agents"] == 12
    assert len(result["agents"]) == 12
    assert result["errors"] == []
    assert result["provider_health"]["status"] == "healthy"
    assert result["provider_health"]["specialists_completed"] == 12
    assert result["provider_health"]["specialists_failed"] == 0
    assert all(agent["attempts"] == 1 for agent in result["agents"])
    assert result["approved"] is True
    assert _FakeCouncilClient.instances[0].max_active == omonux_council.COUNCIL_MAX_CONCURRENCY
    assert _FakeCouncilClient.instances[0].max_active <= len(omonux_council.SPECIALISTS)



def test_failed_agent_is_not_reported_as_a_real_critical_veto():
    votes = [
        {"id": f"agent_{i}", "stance": "BUY", "confidence": 80,
         "veto": False, "status": "completed"}
        for i in range(11)
    ]
    votes.append({
        "id": "red_team", "stance": "HOLD", "confidence": 0,
        "veto": False, "status": "failed",
    })
    summary = summarize_votes(votes, "BUY")
    assert summary["completed_agents"] == 11
    assert summary["vetoes"] == []
    assert summary["approved"] is False


def test_temporary_provider_status_is_retryable():
    request = __import__("httpx").Request("POST", "https://provider.example/v1/chat/completions")
    response = __import__("httpx").Response(503, request=request, json={"error": {"code": "server_is_overloaded"}})
    error = __import__("httpx").HTTPStatusError("unavailable", request=request, response=response)
    assert _is_retryable(error) is True
    assert _failure_category(error) == "PROVIDER_UNAVAILABLE"


def test_billing_quota_429_is_not_retryable():
    httpx = __import__("httpx")
    request = httpx.Request("POST", "https://provider.example/v1/chat/completions")
    response = httpx.Response(429, request=request, json={"error": {"code": "insufficient_quota"}})
    error = httpx.HTTPStatusError("quota exhausted", request=request, response=response)
    assert _is_retryable(error) is False
    assert _failure_category(error) == "BILLING_OR_CONFIGURATION"


def test_provider_can_disable_retries():
    httpx = __import__("httpx")
    request = httpx.Request("POST", "https://provider.example/v1/chat/completions")
    response = httpx.Response(503, request=request, headers={"x-should-retry": "false"})
    error = httpx.HTTPStatusError("do not retry", request=request, response=response)
    assert _is_retryable(error) is False


def test_retry_delay_honors_retry_after_ms():
    httpx = __import__("httpx")
    response = httpx.Response(429, headers={"retry-after-ms": "1250"})
    assert _retry_delay_seconds(response, 1) == pytest.approx(1.25)


def test_retry_delay_honors_retry_after_seconds():
    httpx = __import__("httpx")
    response = httpx.Response(503, headers={"retry-after": "3"})
    assert _retry_delay_seconds(response, 1) == pytest.approx(3.0)


def test_retry_after_longer_than_budget_is_not_shortened():
    httpx = __import__("httpx")
    response = httpx.Response(429, headers={"retry-after": "60"})
    assert _retry_delay_seconds(response, 1) > 12



def test_specialist_retries_temporary_503_and_reports_attempt_count(monkeypatch):
    import httpx
    from app import omonux_council

    class Response:
        def __init__(self, status_code):
            self.status_code = status_code
            self.headers = {}
            self.request = httpx.Request("POST", "https://provider.example/v1/chat/completions")

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("temporary overload", request=self.request,
                                            response=httpx.Response(
                                                self.status_code, request=self.request,
                                                json={"error": {"code": "server_is_overloaded"}}
                                            ))

        def json(self):
            return {"choices": [{"message": {"content": json.dumps(valid_vote())}}]}

    class Client:
        def __init__(self):
            self.calls = 0

        async def post(self, *args, **kwargs):
            self.calls += 1
            return Response(503 if self.calls == 1 else 200)

    async def no_wait(_):
        return None

    monkeypatch.setattr(omonux_council.asyncio, "sleep", no_wait)
    client = Client()
    vote = asyncio.run(omonux_council._run_specialist(
        client, "https://provider.example/v1", "test-key", "test-model",
        "trend", "Trend Analyst", "Assess trend", {"latest_price": 100},
        asyncio.Semaphore(1), "BUY", "crypto",
    ))
    assert client.calls == 2
    assert vote["attempts"] == 2
    assert vote["status"] == "completed"
    assert vote["stance"] == "BUY"
    assert vote["latency_ms"] >= 0
