"""Regression checks for fail-closed AI council vote validation."""
import json
import asyncio

import pytest

from app.omonux_council import _parse_vote, run_council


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
    assert result["approved"] is True
    assert _FakeCouncilClient.instances[0].max_active == omonux_council.COUNCIL_MAX_CONCURRENCY
    assert _FakeCouncilClient.instances[0].max_active <= 6
