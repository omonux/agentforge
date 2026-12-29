"""Regression coverage for the live exchange candle contract.

These tests mock HTTP at the adapter boundary. They verify request shape,
normalization and fail-closed behavior without depending on public API uptime.
"""
import asyncio
import time

import pytest

from app import omonux_exchange_market_data as market_data
from app import omonux_universe as universe


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _Client:
    def __init__(self, response, seen):
        self.response = response
        self.seen = seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, params):
        self.seen["url"] = url
        self.seen["params"] = params
        return self.response


def test_bybit_spot_adapter_uses_v5_kline_and_normalizes_completed_candles(monkeypatch):
    width = 30 * 60_000
    latest_start = (int(time.time() * 1000) // width - 3) * width
    # Bybit returns reverse chronological rows.
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                [str(latest_start), "103", "104", "102", "103.5", "30", "0"],
                [str(latest_start - width), "102", "104", "101", "103", "25", "0"],
            ]
        },
    }
    seen = {}
    monkeypatch.setattr(
        market_data.httpx,
        "AsyncClient",
        lambda **kwargs: _Client(_Response(payload), seen),
    )

    candles = asyncio.run(
        market_data.fetch_market_candles("bybit", "BTCUSDT", "30m", 40)
    )

    assert seen["url"] == "https://api.bybit.com/v5/market/kline"
    assert seen["params"] == {
        "category": "spot",
        "symbol": "BTCUSDT",
        "interval": "30",
        "limit": 40,
    }
    assert [item["time"] for item in candles] == [
        latest_start - width,
        latest_start,
    ]
    assert candles[-1]["close"] == 103.5
    assert all(item["close_time"] < int(time.time() * 1000) for item in candles)


def test_bybit_nonzero_retcode_is_rejected(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        market_data.httpx,
        "AsyncClient",
        lambda **kwargs: _Client(
            _Response({"retCode": 10001, "retMsg": "invalid symbol"}), seen
        ),
    )

    with pytest.raises(ValueError, match="Bybit rejected"):
        asyncio.run(
            market_data.fetch_market_candles("bybit", "BTCUSDT", "30m", 40)
        )


def test_cross_venue_fetch_fails_if_either_venue_is_unavailable(monkeypatch):
    async def fake_fetch(exchange, symbol, interval, limit):
        if exchange == "bybit":
            raise RuntimeError("Bybit unavailable")
        return [{"time": 1, "close": 100.0}]

    monkeypatch.setattr(market_data, "fetch_market_candles", fake_fetch)

    with pytest.raises(RuntimeError, match="Bybit unavailable"):
        asyncio.run(
            market_data.fetch_both_market_candles("BTCUSDT", "30m", 40)
        )


def test_universe_rejects_misaligned_completed_candle_timestamps(monkeypatch):
    left = [
        {"time": index, "open": 100, "high": 101, "low": 99,
         "close": 100, "volume": 10}
        for index in range(50)
    ]
    right = [dict(candle) for candle in left]
    right[-1]["time"] += 30 * 60_000

    async def fake_both(symbol, interval, limit):
        return {"binance": left, "bybit": right}

    monkeypatch.setattr(universe, "fetch_both_market_candles", fake_both)

    result = asyncio.run(universe.scan_market_universe(max_symbols=1))
    market = result["markets"][0]

    assert market["status"] == "unavailable"
    assert market["eligible"] is False
    assert "timestamps do not align" in market["reason"]
    assert result["top_candidates"] == []
