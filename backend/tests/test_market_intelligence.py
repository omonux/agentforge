import pytest

from app.omonux_market_intelligence import (
    PROVIDERS, _market, calculate_strength, get_market_quote, _FAILURES
)


def test_catalog_contains_twenty_distinct_sources():
    assert len(PROVIDERS) == 20
    assert len({p["id"] for p in PROVIDERS}) == 20


@pytest.mark.parametrize(("symbol","expected"), [("BTCUSDT","crypto"),("EURUSD","forex"),("ETH-USD","crypto")])
def test_market_pair_classification(symbol, expected):
    assert _market(symbol)[0] == expected


def test_rejects_ambiguous_pair():
    with pytest.raises(ValueError):
        _market("BTC")


def test_strength_uses_completed_candles_and_returns_indicators():
    candles = []
    for i in range(40):
        close = 100 + i
        candles.append({"open":close-.5,"high":close+1,"low":close-1,"close":close,"volume":100+i})
    result = calculate_strength(candles)
    assert result["trend"] == "BULLISH"
    assert result["momentum"] == "POSITIVE"
    assert result["rsi_14"] == 100
    assert result["evidence_candles"] == 40


@pytest.mark.asyncio
async def test_quote_fails_over_to_next_provider(monkeypatch):
    calls = []
    async def fake(provider, base, quote):
        calls.append(provider)
        if provider == "binance":
            raise RuntimeError("rate limited")
        if provider == "bybit":
            return 100.0
        raise AssertionError("should stop after first valid source")
    monkeypatch.setattr("app.omonux_market_intelligence._provider_quote", fake)
    _FAILURES.pop("binance", None)
    result = await get_market_quote("BTCUSDT")
    assert result["price"] == 100.0
    assert result["source"] == "bybit"
    assert result["failover_used"] is True
    assert calls[:2] == ["binance", "bybit"]
