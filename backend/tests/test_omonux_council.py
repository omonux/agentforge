import pytest

from app.omonux_council import (
    SPECIALISTS,
    _market_evidence,
    _parse_vote,
    build_execution_gate,
    summarize_votes,
)


def test_council_has_twelve_distinct_specialists():
    assert len(SPECIALISTS) == 12
    assert len({item[0] for item in SPECIALISTS}) == 12


def test_parse_vote_accepts_only_known_stances():
    vote = _parse_vote(
        '{"stance":"BUY","confidence":77,"reason":"Trend and momentum align.","evidence":["EMA9 above EMA21"],"veto":false}',
        "trend",
        "Trend Analyst",
    )
    assert vote["stance"] == "BUY"
    assert vote["confidence"] == 77
    assert vote["status"] == "completed"


def test_parse_vote_rejects_invalid_stance():
    with pytest.raises(ValueError):
        _parse_vote('{"stance":"YOLO","confidence":99,"reason":"Trust me"}', "trend", "Trend Analyst")


def test_parse_vote_rejects_missing_reason():
    with pytest.raises(ValueError):
        _parse_vote('{"stance":"BUY","confidence":99}', "trend", "Trend Analyst")


def test_council_evidence_contains_explicit_data_limits():
    candles = [{"time": i, "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100} for i in range(50)]
    evidence = _market_evidence("BTCUSDT", "30m", candles, {"side": "HOLD", "confidence": 50})
    assert evidence["closed_candle_count"] == 50
    assert any("No order-book" in item for item in evidence["limitations"])


def test_council_explains_market_mechanics_without_inventing_order_flow():
    candles = [{"time": i, "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100} for i in range(50)]
    evidence = _market_evidence("BTCUSDT", "30m", candles, {"side": "HOLD", "confidence": 50})
    mechanics = evidence["market_mechanics"]
    assert mechanics["order_flow_observed"] is False
    assert mechanics["verified_news_feed_available"] is False
    assert any("matched trade" in item for item in mechanics["principles"])
    assert any("stop hunting" in item for item in mechanics["principles"])


def test_council_evidence_summarizes_real_completed_timeframes():
    candles = [{"time": i, "open": 10 + i, "high": 12 + i, "low": 9 + i, "close": 10 + i, "volume": 100} for i in range(50)]
    evidence = _market_evidence("BTCUSDT", "30m", candles, {"side": "BUY"}, {"30m": candles, "1h": candles})
    assert set(evidence["multi_timeframe_summaries"]) == {"30m", "1h"}
    assert evidence["multi_timeframe_summaries"]["1h"]["closed_candles"] == 50
    assert "ema_9" in evidence["multi_timeframe_summaries"]["1h"]


def _votes(buy=8, sell=0, veto=False):
    values = []
    for index in range(12):
        stance = "BUY" if index < buy else ("SELL" if index < buy + sell else "HOLD")
        values.append({
            "id": f"agent_{index}", "stance": stance, "confidence": 80,
            "veto": veto and index == 0, "status": "completed",
        })
    return values


def test_consensus_requires_eight_buy_votes_and_all_twelve_agents():
    result = summarize_votes(_votes())
    assert result["approved"] is True
    assert result["decision"] == "MANUAL_REVIEW_CANDIDATE"


def test_consensus_rejects_critical_veto_even_with_majority():
    result = summarize_votes(_votes(veto=True))
    assert result["approved"] is False
    assert result["vetoes"] == ["agent_0"]


def test_consensus_rejects_missing_agent_or_excess_opposition():
    incomplete = _votes()
    incomplete[-1]["status"] = "failed"
    assert summarize_votes(incomplete)["approved"] is False
    assert summarize_votes(_votes(buy=8, sell=2))["approved"] is False


def test_execution_gate_only_qualifies_candidate_for_manual_review():
    summary = summarize_votes(_votes())
    gate = build_execution_gate({"side": "BUY"}, summary)
    assert gate["candidate_status"] == "READY_FOR_MANUAL_REVIEW"
    assert gate["manual_review_eligible"] is True
    assert gate["automatic_live_orders_authorized"] is False
    assert any("human" in item.lower() for item in gate["requirements"])


def test_execution_gate_allows_sell_candidate_when_council_agrees():
    summary = summarize_votes(_votes(buy=0, sell=8), direction="SELL")
    gate = build_execution_gate({"side": "SELL"}, summary)
    assert gate["candidate_status"] == "READY_FOR_MANUAL_REVIEW"
    assert gate["manual_review_eligible"] is True
    assert gate["automatic_live_orders_authorized"] is False


def test_execution_gate_rejects_direction_mismatch():
    summary = summarize_votes(_votes(), direction="BUY")
    gate = build_execution_gate({"side": "SELL"}, summary)
    assert gate["manual_review_eligible"] is False
    assert "The council direction does not match the strategy signal." in gate["blockers"]


@pytest.mark.parametrize("signal,summary", [
    ({"side": "HOLD"}, summarize_votes(_votes())),
    ({"side": "BUY"}, summarize_votes(_votes(veto=True))),
    ({"side": "BUY"}, summarize_votes(_votes(buy=7))),
])
def test_execution_gate_fails_closed(signal, summary):
    gate = build_execution_gate(signal, summary)
    assert gate["candidate_status"] == "BLOCKED"
    assert gate["manual_review_eligible"] is False
    assert gate["automatic_live_orders_authorized"] is False


def test_council_fans_out_all_twelve_specialists_without_a_queued_second_wave(monkeypatch):
    import asyncio
    import app.omonux_council as council

    active = 0
    peak = 0
    provider_slots = []
    all_started = asyncio.Event()

    async def fake_run_specialist(
        client, base_url, api_key, model, specialist_id, name, task,
        evidence, semaphore, direction="BUY", market_type="crypto",
        backup_provider=None, provider_slot=0,
    ):
        nonlocal active, peak
        provider_slots.append(provider_slot)
        async with semaphore:
            active += 1
            peak = max(peak, active)
            if peak == len(SPECIALISTS):
                all_started.set()
            try:
                await asyncio.wait_for(all_started.wait(), timeout=1.0)
            finally:
                active -= 1
        return {
            "id": specialist_id, "name": name, "stance": "BUY",
            "confidence": 80, "reason": "Test vote.", "evidence": ["test"],
            "veto": False, "status": "completed", "attempts": 2,
            "latency_ms": 100,
        }

    monkeypatch.setattr(council, "_run_specialist", fake_run_specialist)
    candles = [
        {"time": i, "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100}
        for i in range(50)
    ]

    result = asyncio.run(council.run_council(
        "BTCUSDT", "30m", candles, {"side": "BUY"},
        "https://provider.example/v1", "test-key", "test-model",
        backup_provider=("https://backup.example/v1", "backup-key", "backup-model"),
    ))

    assert peak == 12
    assert provider_slots.count(0) == 6
    assert provider_slots.count(1) == 6
    assert result["provider_health"]["provider_count"] == 2
    assert result["provider_health"]["backup_failover_enabled"] is True
    assert result["provider_health"]["specialists_completed"] == 12
    assert result["provider_health"]["retries_attempted"] == 12
    assert result["provider_health"]["retries_recovered"] == 12
    assert result["provider_health"]["retries_used"] == 12



def test_specialist_fails_over_to_independent_backup_provider():
    import asyncio
    import httpx
    from app.omonux_council import _run_specialist

    class FakeClient:
        def __init__(self):
            self.urls = []

        async def post(self, url, headers, json):
            self.urls.append(url)
            if "primary.example" in url:
                request = httpx.Request("POST", url)
                return httpx.Response(
                    429, request=request,
                    headers={"retry-after": "30"},
                    json={"error": {"code": "rate_limit_exceeded"}},
                )
            request = httpx.Request("POST", url)
            return httpx.Response(
                200, request=request,
                json={"choices": [{"message": {"content": (
                    '{"stance":"BUY","confidence":80,"reason":"Backup provider responded.",'
                    '"evidence":["completed candle evidence"],"veto":false}'
                )}}]},
            )

    async def run():
        client = FakeClient()
        semaphore = asyncio.Semaphore(12)
        vote = await _run_specialist(
            client, "https://primary.example/v1", "primary-key", "primary-model",
            "trend", "Trend Analyst", "Assess trend.", {"symbol": "BTCUSDT"},
            semaphore, "BUY", "crypto",
            backup_provider=("https://backup.example/v1", "backup-key", "backup-model"),
            provider_slot=0,
        )
        return client, vote

    client, vote = asyncio.run(run())
    assert client.urls == [
        "https://primary.example/v1/chat/completions",
        "https://backup.example/v1/chat/completions",
    ]
    assert vote["status"] == "completed"
    assert vote["attempts"] == 2
    assert vote["stance"] == "BUY"
