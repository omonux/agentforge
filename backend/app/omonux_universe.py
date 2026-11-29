"""Bounded 50-market Binance/Bybit Spot discovery for OMONUX.

Public market data only. This module never reads credentials or submits orders.
It ranks a curated liquid USDT Spot universe and fails closed when either venue
is missing, candles are stale, or venue prices diverge beyond the configured cap.
"""
from __future__ import annotations

import asyncio
from typing import Any

from .omonux_engine import build_signal
from .omonux_arbitrage_research import analyze_discrepancy
from .omonux_exchange_market_data import (
    fetch_both_market_candles,
    fetch_coinbase_research_candles,
    fetch_market_candles,
)

# Curated, common USDT Spot pairs. Exchange listing/availability is verified at scan time.
UNIVERSE_SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
    "ADAUSDT", "DOGEUSDT", "TRXUSDT", "AVAXUSDT", "LINKUSDT",
    "DOTUSDT", "MATICUSDT", "LTCUSDT", "BCHUSDT", "NEARUSDT",
    "ATOMUSDT", "UNIUSDT", "ETCUSDT", "XLMUSDT", "FILUSDT",
    "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "SUIUSDT",
    "SEIUSDT", "TIAUSDT", "ICPUSDT", "AAVEUSDT", "RUNEUSDT",
    "FTMUSDT", "ALGOUSDT", "VETUSDT", "HBARUSDT", "EOSUSDT",
    "GRTUSDT", "MKRUSDT", "SNXUSDT", "CRVUSDT", "LDOUSDT",
    "IMXUSDT", "STXUSDT", "THETAUSDT", "EGLDUSDT", "SANDUSDT",
    "MANAUSDT", "AXSUSDT", "CHZUSDT", "APEUSDT", "PEPEUSDT",
)


async def _fetch_research_fallback(symbol: str, interval: str, limit: int) -> tuple[str, list[dict[str, Any]]]:
    """Try surviving venues for research if the Binance/Bybit cross-check fails."""
    errors = []
    for venue in ("binance", "bybit"):
        try:
            candles = await fetch_market_candles(venue, symbol, interval, limit)
            if len(candles) >= 40:
                return venue, candles
            errors.append(f"{venue.title()} returned too few completed candles")
        except Exception as exc:
            errors.append(f"{venue.title()} {type(exc).__name__}")
    try:
        product, candles = await fetch_coinbase_research_candles(symbol, interval, limit)
        if len(candles) >= 40:
            return f"Coinbase {product} USD proxy", candles
        errors.append("Coinbase returned too few completed candles")
    except Exception as exc:
        errors.append(f"Coinbase {type(exc).__name__}")
    raise ValueError("No usable research feed: " + ", ".join(errors))


async def scan_market_universe(
    interval: str = "30m",
    limit: int = 120,
    max_symbols: int = 50,
    max_price_divergence_pct: float = 0.35,
) -> dict[str, Any]:
    """Compare venues and keep fallback-only research out of paper candidates."""
    symbols = UNIVERSE_SYMBOLS[: max(1, min(int(max_symbols), 50))]
    semaphore = asyncio.Semaphore(8)

    async def inspect(symbol: str) -> dict[str, Any]:
        async with semaphore:
            try:
                try:
                    venues = await fetch_both_market_candles(symbol, interval, limit)
                except Exception:
                    venue, candles = await _fetch_research_fallback(symbol, interval, limit)
                    signal = build_signal(symbol, candles)
                    direction = signal.get("side")
                    return {
                        "symbol": symbol, "status": "research_only",
                        "signal": direction if direction in ("BUY", "SELL") else "HOLD",
                        "confidence": signal.get("directional_confidence", 0),
                        "rank_score": 0,
                        "research_rank_score": signal.get("directional_confidence", 0),
                        "source": venue, "price_divergence_pct": None,
                        "candle_time": candles[-1]["time"], "completed_candles": len(candles),
                        "eligible": False,
                        "research_eligible": direction in ("BUY", "SELL"),
                        "reason": "Single-feed fallback provides research context only. Cross-exchange confirmation is missing, so this symbol is excluded from paper-order candidates.",
                    }
                left, right = venues["binance"], venues["bybit"]
                if len(left) < 40 or len(right) < 40:
                    raise ValueError("Insufficient completed candles on both venues.")
                b, y = left[-1], right[-1]
                if b["time"] != y["time"]:
                    raise ValueError("Latest completed candle timestamps do not align.")
                mid = (float(b["close"]) + float(y["close"])) / 2
                divergence = abs(float(b["close"]) - float(y["close"])) / mid * 100 if mid else 999
                discrepancy = analyze_discrepancy(float(b["close"]), float(y["close"]))
                signal = build_signal(symbol, left)
                eligible = divergence <= max_price_divergence_pct
                score = signal["directional_confidence"] if signal["side"] in ("BUY", "SELL") and eligible else 0
                return {
                    "symbol": symbol, "status": "ready" if eligible else "divergent",
                    "signal": signal["side"] if eligible else "HOLD",
                    "confidence": signal["directional_confidence"], "rank_score": score,
                    "binance_price": b["close"], "bybit_price": y["close"],
                    "price_divergence_pct": round(divergence, 4),
                    "discrepancy_research": discrepancy,
                    "candle_time": b["time"], "completed_candles": min(len(left), len(right)),
                    "source": "Binance + Bybit", "eligible": eligible,
                    "research_eligible": False,
                    "reason": None if eligible else "Venue price divergence exceeds safety threshold.",
                }
            except Exception as exc:
                return {
                    "symbol": symbol, "status": "unavailable", "signal": "HOLD",
                    "confidence": 0, "rank_score": 0, "eligible": False,
                    "research_eligible": False,
                    "reason": str(exc)[:180],
                }

    markets = await asyncio.gather(*(inspect(symbol) for symbol in symbols))
    ranked = sorted(markets, key=lambda item: (item["rank_score"], item["confidence"]), reverse=True)
    return {
        "universe_size": len(symbols),
        "venues": ["binance_spot", "bybit_spot", "coinbase_usd_research_proxy"],
        "interval": interval,
        "markets_checked": len(markets),
        "markets_ready": sum(item["status"] == "ready" for item in markets),
        "markets_research_only": sum(item["status"] == "research_only" for item in markets),
        "markets_unavailable": sum(item["status"] == "unavailable" for item in markets),
        "top_candidates": [item for item in ranked if item["rank_score"] > 0][:10],
        "research_candidates": [item for item in ranked if item.get("research_eligible")],
        "markets": ranked,
        "execution": "research_and_paper_candidate_only",
        "notice": "Single-feed fallback results provide research context only and are excluded from paper-order candidates. A paper entry still requires aligned Binance and Bybit candles, council approval, and deterministic risk checks. Scores do not predict profit.",
    }
