from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.alpaca_paper_crypto_auto import (
    CRYPTO_BARS_TOTAL_LIMIT,
    CRYPTO_SCAN_CANDLES,
    UNIVERSE,
    _bars_params,
    _bars_signal,
    _planned_quantity,
)


def test_crypto_bars_request_has_enough_total_rows_for_every_pair():
    end = datetime.now(timezone.utc)

    params = _bars_params(list(UNIVERSE), end)

    assert params["symbols"] == ",".join(UNIVERSE)
    assert params["timeframe"] == "5Min"
    assert datetime.fromisoformat(params["end"]) == end
    assert end - datetime.fromisoformat(params["start"]) == timedelta(minutes=5 * CRYPTO_SCAN_CANDLES)
    assert params["sort"] == "asc"
    # Alpaca applies `limit` across all symbols, so it must cover each
    # symbol's entire requested candle window, not just 100 rows total.
    assert CRYPTO_BARS_TOTAL_LIMIT >= len(UNIVERSE) * CRYPTO_SCAN_CANDLES


def test_crypto_scan_uses_completed_candles_and_filters_an_open_bar():
    now = datetime.now(timezone.utc)
    bars = []
    for index in range(40):
        price = 100 + index * 0.2
        opened = now - timedelta(minutes=6 + (39 - index) * 5)
        bars.append({"t": opened.isoformat(), "o": price - 0.1, "h": price + 0.3,
                     "l": price - 0.2, "c": price, "v": 100})
    # A still-forming candle must not be mistaken for the latest completed bar.
    bars.append({"t": (now - timedelta(minutes=2)).isoformat(), "o": 108,
                 "h": 109, "l": 107, "c": 108.5, "v": 100})

    row, setup = _bars_signal("BTC/USD", bars, now)

    assert row["status"] == "eligible"
    assert setup is not None
    assert setup["entry"] == Decimal("107.8")
    assert setup["stop"] < setup["entry"] < setup["target"]


def test_crypto_quantity_caps_notional_and_stop_limit_risk():
    quantity = _planned_quantity(Decimal("100"), Decimal("0.001"), Decimal("0.001"))

    assert quantity == Decimal("1")
    assert quantity * Decimal("100") <= Decimal("100")
    assert quantity * Decimal("100") * Decimal("0.025") <= Decimal("5")


def test_crypto_quantity_skips_pair_when_exchange_minimum_exceeds_caps():
    quantity = _planned_quantity(Decimal("100"), Decimal("0.001"), Decimal("2"))

    assert quantity == 0
