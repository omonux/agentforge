import pytest

from app.omonux_strategy_guard import evaluate_entry_quality, performance_pause


def candles(start: float = 100.0, step: float = 0.1):
    return [{"close": start + step * index} for index in range(40)]


def aligned_timeframes():
    return {interval: candles() for interval in ("15m", "1h", "4h")}


def test_entry_quality_requires_confirmed_trend_across_timeframes():
    result = evaluate_entry_quality(
        "BUY",
        {"atr_percent": 1.2, "volume_ratio_to_previous_20": 0.9},
        aligned_timeframes(),
    )
    assert result["eligible"] is True
    assert all(item["aligned"] for item in result["timeframes"].values())


def test_entry_quality_blocks_conflicting_higher_timeframe():
    evidence = aligned_timeframes()
    evidence["4h"] = candles(start=105.0, step=-0.1)
    result = evaluate_entry_quality(
        "BUY",
        {"atr_percent": 1.2, "volume_ratio_to_previous_20": 0.9},
        evidence,
    )
    assert result["eligible"] is False
    assert any("4h" in reason for reason in result["reasons"])


@pytest.mark.parametrize(
    "analysis",
    [
        {"atr_percent": 6.0, "volume_ratio_to_previous_20": 1.0},
        {"atr_percent": 1.0, "volume_ratio_to_previous_20": 0.2},
        {"atr_percent": 1.0, "volume_ratio_to_previous_20": None},
    ],
)
def test_entry_quality_blocks_high_volatility_or_weak_volume(analysis):
    result = evaluate_entry_quality("BUY", analysis, aligned_timeframes())
    assert result["eligible"] is False


def test_entry_quality_blocks_missing_timeframe_data():
    result = evaluate_entry_quality(
        "BUY",
        {"atr_percent": 1.0, "volume_ratio_to_previous_20": 1.0},
        {"15m": candles(), "1h": candles()},
    )
    assert result["eligible"] is False
    assert any("4h" in reason for reason in result["reasons"])


def test_performance_pause_uses_only_recent_cost_adjusted_exits():
    events = [
        {"pnl": -0.03, "details": "STOP_LOSS; estimated_net_pnl=-0.03"},
        {"pnl": 0.01, "details": "legacy gross-only close"},
    ] + [
        {"pnl": -0.02, "details": "STOP_LOSS; estimated_net_pnl=-0.02"}
        for _ in range(9)
    ]
    result = performance_pause(events)
    assert result is not None
    assert result["closed_trades"] == 10
    assert result["net_pnl"] < 0
    assert result["profit_factor"] < 1


def test_performance_pause_waits_for_ten_cost_adjusted_exits():
    events = [{"pnl": -0.02, "details": "estimated_net_pnl=-0.02"} for _ in range(9)]
    assert performance_pause(events) is None


def test_performance_pause_does_not_pause_positive_recent_results():
    events = [
        {"pnl": 0.03, "details": "estimated_net_pnl=0.03"}
        for _ in range(6)
    ] + [
        {"pnl": -0.01, "details": "estimated_net_pnl=-0.01"}
        for _ in range(4)
    ]
    assert performance_pause(events) is None
