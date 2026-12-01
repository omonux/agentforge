"""Strict, deterministic filters compiled from a user's paper-strategy prompt.

The LLM may translate a prompt into this schema, but cannot supply executable
code, position sizing, order actions, live mode, or overrides for hard risk
controls. These filters only narrow the existing technical candidate set.
"""
from __future__ import annotations

import math
from typing import Any

_FIELDS = {
    "symbols", "direction", "rsi_min", "rsi_max", "ema_trend",
    "min_volume_ratio", "max_atr_percent", "summary",
    "unsupported_requirements",
}


def validate_strategy_spec(raw: Any, allowed_symbols: set[str] | list[str] | tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("The strategy compiler did not return a JSON object.")
    unknown = set(raw) - _FIELDS
    if unknown:
        raise ValueError("The strategy compiler returned unsupported fields: " + ", ".join(sorted(unknown)))
    unsupported = raw.get("unsupported_requirements", [])
    if not isinstance(unsupported, list) or any(not isinstance(item, str) for item in unsupported):
        raise ValueError("Unsupported data requirements must be returned as a list of explanations.")
    if unsupported:
        raise ValueError("This prompt needs unavailable or unsupported data: " + "; ".join(unsupported[:4]))

    symbols = raw.get("symbols", ["ANY"])
    if not isinstance(symbols, list) or not symbols or any(not isinstance(item, str) for item in symbols):
        raise ValueError("Choose one or more supported symbols, or ANY.")
    symbols = list(dict.fromkeys(item.strip().upper().replace("/", "").replace("-", "") for item in symbols))
    universe = {item.upper().replace("/", "").replace("-", "") for item in allowed_symbols}
    if "ANY" in symbols and len(symbols) != 1:
        raise ValueError("ANY must be the only symbol selection.")
    if symbols != ["ANY"]:
        invalid = [item for item in symbols if item not in universe]
        if invalid:
            raise ValueError("Unsupported market symbol(s): " + ", ".join(invalid[:8]))

    direction = str(raw.get("direction", "BOTH")).upper()
    if direction not in {"BUY", "SELL", "BOTH"}:
        raise ValueError("Direction must be BUY, SELL, or BOTH.")
    ema_trend = str(raw.get("ema_trend", "any")).lower()
    if ema_trend not in {"any", "up", "down"}:
        raise ValueError("Trend must be any, up, or down.")

    def optional_number(name: str, minimum: float, maximum: float) -> float | None:
        value = raw.get(name)
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError(f"{name} must be a number.")
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number.") from None
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be between {minimum:g} and {maximum:g}.")
        return value

    rsi_min = optional_number("rsi_min", 0, 100)
    rsi_max = optional_number("rsi_max", 0, 100)
    if rsi_min is not None and rsi_max is not None and rsi_min >= rsi_max:
        raise ValueError("RSI minimum must be lower than RSI maximum.")
    # These bounds preserve, and may tighten, the existing hard-coded gates.
    min_volume = optional_number("min_volume_ratio", 0.5, 3.0)
    max_atr = optional_number("max_atr_percent", 0.1, 5.0)
    summary = raw.get("summary", "")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 240:
        raise ValueError("The compiler must provide a short strategy summary (up to 240 characters).")

    return {
        "symbols": symbols,
        "direction": direction,
        "rsi_min": rsi_min,
        "rsi_max": rsi_max,
        "ema_trend": ema_trend,
        "min_volume_ratio": 0.5 if min_volume is None else min_volume,
        "max_atr_percent": 5.0 if max_atr is None else max_atr,
        "summary": summary.strip(),
        "unsupported_requirements": [],
    }


def evaluate_strategy_spec(spec: dict[str, Any], symbol: str, signal: dict[str, Any]) -> dict[str, Any]:
    """Return eligibility and plain reasons; never changes the signal or sizing."""
    reasons: list[str] = []
    symbol = symbol.upper().replace("/", "").replace("-", "")
    if spec["symbols"] != ["ANY"] and symbol not in spec["symbols"]:
        reasons.append("Symbol is outside the prompt strategy's selected market list.")
    if spec["direction"] != "BOTH" and signal.get("side") != spec["direction"]:
        reasons.append(f"Prompt strategy allows {spec['direction']} only; technical signal is {signal.get('side', 'unknown')}.")
    indicators = signal.get("indicators") or {}
    analysis = signal.get("analysis") or {}
    rsi = indicators.get("rsi_14")
    if not isinstance(rsi, (int, float)) or not math.isfinite(float(rsi)):
        reasons.append("RSI evidence is unavailable.")
    else:
        if spec["rsi_min"] is not None and float(rsi) < spec["rsi_min"]:
            reasons.append(f"RSI {float(rsi):.2f} is below prompt minimum {spec['rsi_min']:.2f}.")
        if spec["rsi_max"] is not None and float(rsi) > spec["rsi_max"]:
            reasons.append(f"RSI {float(rsi):.2f} is above prompt maximum {spec['rsi_max']:.2f}.")
    ema9, ema21 = indicators.get("ema_9"), indicators.get("ema_21")
    if spec["ema_trend"] != "any":
        if not isinstance(ema9, (int, float)) or not isinstance(ema21, (int, float)):
            reasons.append("EMA trend evidence is unavailable.")
        elif spec["ema_trend"] == "up" and float(ema9) <= float(ema21):
            reasons.append("Prompt requires an upward EMA trend (EMA 9 above EMA 21).")
        elif spec["ema_trend"] == "down" and float(ema9) >= float(ema21):
            reasons.append("Prompt requires a downward EMA trend (EMA 9 below EMA 21).")
    volume = analysis.get("volume_ratio_to_previous_20")
    if not isinstance(volume, (int, float)) or not math.isfinite(float(volume)):
        reasons.append("Volume evidence is unavailable.")
    elif float(volume) < spec["min_volume_ratio"]:
        reasons.append(f"Volume ratio {float(volume):.3f} is below prompt minimum {spec['min_volume_ratio']:.3f}.")
    atr_percent = analysis.get("atr_percent")
    if not isinstance(atr_percent, (int, float)) or not math.isfinite(float(atr_percent)):
        reasons.append("ATR volatility evidence is unavailable.")
    elif float(atr_percent) > spec["max_atr_percent"]:
        reasons.append(f"ATR {float(atr_percent):.3f}% is above prompt maximum {spec['max_atr_percent']:.3f}%.")
    return {"eligible": not reasons, "reasons": reasons}
