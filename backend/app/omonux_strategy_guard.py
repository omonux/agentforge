"""Deterministic entry-quality and paper-performance guards.

These rules filter weak simulated entries and pause new entries after poor
observed, cost-adjusted paper results. They do not predict profit.
"""
from __future__ import annotations

import math
from typing import Any

_REQUIRED_TIMEFRAMES = ("15m", "1h", "4h")


def _ema(values: list[float], period: int) -> float:
    alpha = 2 / (period + 1)
    result = values[0]
    for value in values[1:]:
        result = value * alpha + result * (1 - alpha)
    return result


def evaluate_entry_quality(
    side: str,
    signal_analysis: dict[str, Any],
    timeframe_candles: dict[str, list[dict[str, Any]]],
    *,
    minimum_volume_ratio: float = 0.5,
    maximum_atr_percent: float = 5.0,
) -> dict[str, Any]:
    """Require non-conflicting closed-candle trend evidence before AI review."""
    if side not in {"BUY", "SELL"}:
        return {"eligible": False, "reasons": ["Technical signal is not directional."], "timeframes": {}}
    reasons: list[str] = []
    atr_percent = signal_analysis.get("atr_percent")
    volume_ratio = signal_analysis.get("volume_ratio_to_previous_20")
    try:
        if atr_percent is None or not math.isfinite(float(atr_percent)):
            reasons.append("ATR evidence is unavailable.")
        elif float(atr_percent) > maximum_atr_percent:
            reasons.append(f"Volatility is too high ({float(atr_percent):.2f}% ATR).")
        if volume_ratio is None or not math.isfinite(float(volume_ratio)):
            reasons.append("Volume confirmation is unavailable.")
        elif float(volume_ratio) < minimum_volume_ratio:
            reasons.append(f"Recent volume is too low ({float(volume_ratio):.2f}x baseline).")
    except (TypeError, ValueError):
        reasons.append("Signal quality metrics are invalid.")

    summaries: dict[str, dict[str, Any]] = {}
    for interval in _REQUIRED_TIMEFRAMES:
        candles = timeframe_candles.get(interval) or []
        if len(candles) < 22:
            reasons.append(f"Not enough completed {interval} candles for trend confirmation.")
            continue
        try:
            closes = [float(candle["close"]) for candle in candles]
            if any(not math.isfinite(value) or value <= 0 for value in closes):
                raise ValueError("Invalid close")
            fast = _ema(closes, 9)
            slow = _ema(closes, 21)
            return_pct = (closes[-1] / closes[-6] - 1) * 100
            aligned = fast > slow and return_pct > 0 if side == "BUY" else fast < slow and return_pct < 0
            summaries[interval] = {
                "ema_aligned": fast > slow if side == "BUY" else fast < slow,
                "five_candle_return_percent": round(return_pct, 4),
                "aligned": bool(aligned),
            }
            if not aligned:
                reasons.append(f"{interval} trend or five-candle momentum conflicts with {side}.")
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            reasons.append(f"{interval} candle data is invalid.")

    return {
        "eligible": not reasons,
        "reasons": reasons,
        "timeframes": summaries,
        "limits": {"minimum_volume_ratio": minimum_volume_ratio, "maximum_atr_percent": maximum_atr_percent},
    }


def performance_pause(net_exit_events: list[dict[str, Any]], minimum_trades: int = 10) -> dict[str, Any] | None:
    """Pause entries when the latest verified-cost exits show negative expectancy."""
    usable = []
    for event in net_exit_events:
        details = str(event.get("details") or "")
        if "estimated_net_pnl=" not in details:
            continue
        try:
            pnl = float(event.get("pnl"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(pnl):
            usable.append(pnl)
    if len(usable) < minimum_trades:
        return None
    sample = usable[:minimum_trades]
    wins = sum(value for value in sample if value > 0)
    losses = -sum(value for value in sample if value < 0)
    net = sum(sample)
    profit_factor = wins / losses if losses > 0 else None
    if net >= 0 and (profit_factor is None or profit_factor >= 1.0):
        return None
    return {
        "closed_trades": len(sample),
        "net_pnl": round(net, 6),
        "profit_factor": round(profit_factor, 4) if profit_factor is not None else None,
        "reason": "Recent cost-adjusted paper results are below break-even; new entries paused.",
    }
