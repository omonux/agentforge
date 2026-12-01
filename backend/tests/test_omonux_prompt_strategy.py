import pytest

from app.omonux_prompt_strategy import evaluate_strategy_spec, validate_strategy_spec


UNIVERSE = {"BTCUSDT", "ETHUSDT", "LINKUSDT"}


def valid_raw(**updates):
    value = {
        "symbols": ["BTCUSDT"],
        "direction": "BUY",
        "rsi_min": 50,
        "rsi_max": 70,
        "ema_trend": "up",
        "min_volume_ratio": 0.8,
        "max_atr_percent": 4.0,
        "summary": "Buy only a liquid upward-trending setup.",
        "unsupported_requirements": [],
    }
    value.update(updates)
    return value


def valid_signal():
    return {
        "side": "BUY",
        "indicators": {"rsi_14": 60, "ema_9": 101, "ema_21": 100},
        "analysis": {"volume_ratio_to_previous_20": 1.1, "atr_percent": 2.0},
    }


def test_strategy_spec_accepts_supported_tightening_filters():
    spec = validate_strategy_spec(valid_raw(), UNIVERSE)
    assert spec["symbols"] == ["BTCUSDT"]
    assert evaluate_strategy_spec(spec, "BTCUSDT", valid_signal()) == {"eligible": True, "reasons": []}


@pytest.mark.parametrize("updates", [
    {"symbols": ["DOGEUSDT"]},
    {"direction": "SHORT"},
    {"rsi_min": 75, "rsi_max": 70},
    {"min_volume_ratio": 0.2},
    {"max_atr_percent": 8},
    {"unsupported_requirements": ["Order-book imbalance feed is not connected."]},
    {"leverage": 5},
])
def test_unsupported_or_unsafe_prompt_rules_are_rejected(updates):
    with pytest.raises(ValueError):
        validate_strategy_spec(valid_raw(**updates), UNIVERSE)


def test_prompt_filter_rejects_wrong_direction_and_missing_evidence():
    spec = validate_strategy_spec(valid_raw(), UNIVERSE)
    signal = valid_signal()
    signal["side"] = "SELL"
    signal["analysis"]["volume_ratio_to_previous_20"] = None
    result = evaluate_strategy_spec(spec, "BTCUSDT", signal)
    assert result["eligible"] is False
    assert any("allows BUY only" in reason for reason in result["reasons"])
    assert any("Volume evidence is unavailable" in reason for reason in result["reasons"])


def test_prompt_filter_never_accepts_unselected_symbol():
    spec = validate_strategy_spec(valid_raw(), UNIVERSE)
    result = evaluate_strategy_spec(spec, "ETHUSDT", valid_signal())
    assert not result["eligible"]
