"""Opt-in Alpaca Paper stock automation with a durable daily order claim."""
import asyncio
import json
from datetime import datetime, timedelta, timezone, time as datetime_time
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import uuid
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .main import current_ai_config, db, trading_safety_status, get_auto_trade_strategy_prompt
from .omonux_council import run_council
from .omonux_engine import build_signal
from .omonux_integrations import read_secret
from .omonux_live_account import (
    MAX_PAPER_PLANNED_RISK_USD,
    AlpacaPaperBracket,
    alpaca_paper_bracket,
)

router = APIRouter(prefix="/api/v1/trading/alpaca-paper-auto")
PAPER = "https://paper-api.alpaca.markets"
AUTO_ORDER_PREFIX = "af-auto-"
MAX_PLANNED_RISK_USD = MAX_PAPER_PLANNED_RISK_USD
STOP_RISK_FRACTION = Decimal("0.005")
CENT = Decimal("0.01")
SCAN_UNIVERSE = (
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "GOOG", "AVGO", "BRK.B", "JPM",
    "XOM", "LLY", "WMT", "V", "MA", "COST", "ORCL", "NFLX", "JNJ", "ABBV",
    "PG", "HD", "CVX", "KO", "MRK", "BAC", "CRM", "AMD", "CSCO", "ACN",
    "IBM", "GE", "CAT", "RTX", "UNH", "TMO", "LIN", "NKE", "MCD", "DIS",
    "WFC", "C", "GS", "SPGI", "QCOM", "TXN", "NOW", "AMAT", "MU", "INTU",
    "ISRG", "ABT", "PEP", "PM", "COP", "UPS", "HON", "ADP", "LOW", "DHR",
    "DE", "BLK", "BKNG", "ANET", "PLTR", "COIN", "UBER", "ABNB", "DASH", "SHOP",
    "TGT", "MSTR", "TSM", "ARM", "PANW", "SNPS", "CDNS", "KLAC", "LRCX", "MDLZ",
    "PFE", "CEG", "SOFI", "HOOD", "PYPL", "XYZ", "FDX", "BA", "MMM", "CVS",
    "AMGN", "GILD", "VRTX", "REGN", "BSX", "SYK", "ICE", "CME", "MO", "DUK",
    "SPY", "QQQ", "IWM", "DIA", "XLF", "XLK", "XLE", "XLV", "SMH", "VOO",
)


def _paper_levels(entry: Decimal) -> tuple[Decimal, Decimal, Decimal] | None:
    """Return cent-aligned stop, 2R target, and planned one-share stop risk."""
    if not entry.is_finite() or entry <= CENT:
        return None
    risk_budget = min(MAX_PLANNED_RISK_USD, entry * STOP_RISK_FRACTION)
    stop = (entry - risk_budget).quantize(CENT, rounding=ROUND_UP)
    if stop >= entry:
        stop = entry - CENT
    planned_risk = entry - stop
    if planned_risk <= 0 or planned_risk > MAX_PLANNED_RISK_USD:
        return None
    target = (entry + planned_risk * 2).quantize(CENT, rounding=ROUND_UP)
    return stop, target, planned_risk


def _resistance_price(bars: list[dict], entry: Decimal, risk: Decimal) -> Decimal | None:
    """Pick the nearest recent five-minute swing high with at least 2R room."""
    highs = []
    for bar in bars:
        high = _decimal(bar.get("h"))
        if high > 0:
            highs.append(high)
    pivots = [highs[index] for index in range(1, len(highs) - 1)
              if highs[index] >= highs[index - 1]
              and highs[index] >= highs[index + 1]
              and highs[index] > entry]
    eligible = [level for level in pivots if level - entry >= risk * 2]
    return min(eligible) if eligible else None


def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_auto (
        id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
        last_day TEXT, message TEXT NOT NULL DEFAULT 'Waiting for activation'
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_activity (
        id TEXT PRIMARY KEY, created TEXT NOT NULL, message TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_scan_snapshot (
        id INTEGER PRIMARY KEY, updated_at TEXT NOT NULL, payload TEXT NOT NULL
    )""")
    conn.execute("INSERT INTO alpaca_paper_auto(id) VALUES(1) ON CONFLICT(id) DO NOTHING")


def _store_scan(snapshot: dict):
    encoded = json.dumps(snapshot, separators=(",", ":"))
    with db() as conn:
        _ensure(conn)
        conn.execute("""INSERT INTO alpaca_paper_scan_snapshot(id,updated_at,payload) VALUES(1,?,?)
            ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at,payload=excluded.payload""",
            (snapshot.get("scanned_at", datetime.now(timezone.utc).isoformat()), encoded))


@router.get("/universe")
def universe_status():
    with db() as conn:
        _ensure(conn)
        row = conn.execute("SELECT payload FROM alpaca_paper_scan_snapshot WHERE id=1").fetchone()
        return json.loads(row["payload"]) if row else {
            "status": "not_scanned", "message": "The multi-stock scanner has not run yet.",
            "symbols_scanned": 0, "universe_size": len(SCAN_UNIVERSE),
            "eligible_count": 0, "symbols": list(SCAN_UNIVERSE), "rows": [], "ranked_candidates": [],
        }


@router.get("")
def status():
    with db() as conn:
        _ensure(conn)
        snapshot = dict(conn.execute("SELECT enabled,last_day,message FROM alpaca_paper_auto WHERE id=1").fetchone())
        snapshot["activity"] = [dict(row) for row in conn.execute(
            "SELECT id,created,message FROM alpaca_paper_activity ORDER BY created DESC LIMIT 20"
        ).fetchall()]
        return snapshot


class Settings(BaseModel):
    enabled: bool


@router.put("")
async def configure(settings: Settings):
    if settings.enabled and not all(read_secret(f"alpaca_paper_api_{key}") for key in ("key", "secret")):
        raise HTTPException(409, "Connect Alpaca Paper first.")
    if settings.enabled:
        ai_base, ai_key, ai_model = await run_in_threadpool(current_ai_config)
        if not all((ai_base, ai_key, ai_model)):
            raise HTTPException(409, "Configure the shared AI provider key, base URL, and model before enabling the Alpaca Paper council.")
    if settings.enabled and trading_safety_status().get("emergency_stopped"):
        raise HTTPException(423, "The shared trading emergency stop is active. Review it and reset it before enabling paper automation.")
    if settings.enabled:
        try:
            headers = await run_in_threadpool(_headers)
            async with httpx.AsyncClient(timeout=10, headers=headers, follow_redirects=False) as client:
                response = await client.get(PAPER + "/v2/account")
                response.raise_for_status()
                account = response.json()
            if account.get("status") != "ACTIVE" or account.get("trading_blocked") is not False or account.get("account_blocked") is not False:
                raise HTTPException(409, "Alpaca Paper account is not active or is blocked from trading.")
        except HTTPException:
            raise
        except (httpx.HTTPStatusError, httpx.RequestError, ValueError) as exc:
            raise HTTPException(409, "Could not verify the Alpaca Paper account. Check that these are Paper API credentials.") from exc
    with db() as conn:
        _ensure(conn)
        conn.execute("UPDATE alpaca_paper_auto SET enabled=?,message=? WHERE id=1",
                     (int(settings.enabled), "Waiting for the next scan" if settings.enabled else "Paused"))
    return status()


def _decimal(value) -> Decimal:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else Decimal(0)
    except (ValueError, TypeError, ArithmeticError):
        return Decimal(0)


@router.get("/performance")
async def performance():
    """Read-only AI-attributed P&L from Alpaca Paper bracket orders."""
    headers = await run_in_threadpool(_headers)
    if not all(headers.values()):
        raise HTTPException(409, "Connect Alpaca Paper to load AI trade results.")
    try:
        async with httpx.AsyncClient(timeout=10, headers=headers, follow_redirects=False) as client:
            response = await client.get(PAPER + "/v2/orders", params={
                "status": "all", "limit": 500, "nested": "true",
            })
            response.raise_for_status()
            orders = response.json()
            if not isinstance(orders, list):
                raise ValueError("Unexpected Alpaca order history response")

            ai_orders = [order for order in orders
                         if isinstance(order, dict)
                         and str(order.get("client_order_id", "")).startswith(AUTO_ORDER_PREFIX)]
            realized = Decimal(0)
            open_positions = []
            closed_trades = wins = losses = 0
            for order in ai_orders:
                entry_qty = max(Decimal(0), _decimal(order.get("filled_qty")))
                entry_price = _decimal(order.get("filled_avg_price"))
                remaining = entry_qty
                trade_realized = Decimal(0)
                legs = order.get("legs") if isinstance(order.get("legs"), list) else []
                legs = [leg for leg in legs if isinstance(leg, dict)]
                for leg in sorted(legs, key=lambda item: str(item.get("filled_at") or "")):
                    if leg.get("status") != "filled":
                        continue
                    exit_qty = min(remaining, max(Decimal(0), _decimal(leg.get("filled_qty"))))
                    exit_price = _decimal(leg.get("filled_avg_price"))
                    if exit_qty and entry_price > 0 and exit_price > 0:
                        trade_realized += (exit_price - entry_price) * exit_qty
                        remaining -= exit_qty
                realized += trade_realized
                if entry_qty > 0 and remaining <= 0:
                    closed_trades += 1
                    wins += int(trade_realized > 0)
                    losses += int(trade_realized < 0)
                elif remaining > 0 and entry_price > 0:
                    open_positions.append({
                        "symbol": order.get("symbol", ""),
                        "quantity": float(remaining),
                        "entry_price": float(entry_price),
                        "client_order_id": order.get("client_order_id"),
                    })

            unrealized: Decimal | None = Decimal(0)
            if open_positions:
                try:
                    for position in open_positions:
                        position_response = await client.get(
                            PAPER + f"/v2/positions/{position['symbol']}")
                        position_response.raise_for_status()
                        position_data = position_response.json()
                        mark = _decimal(position_data.get("current_price"))
                        if mark <= 0:
                            raise ValueError("Alpaca did not return a valid mark price")
                        pnl = (mark - Decimal(str(position["entry_price"]))) * Decimal(str(position["quantity"]))
                        position["mark_price"] = float(mark)
                        position["unrealized_pnl_usd"] = float(pnl)
                        unrealized += pnl
                except (httpx.HTTPStatusError, httpx.RequestError, ValueError):
                    unrealized = None
            state = await run_in_threadpool(status)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"Alpaca Paper results returned HTTP {exc.response.status_code}.") from exc
    except (httpx.RequestError, ValueError) as exc:
        raise HTTPException(502, "Could not verify AI trade results from Alpaca Paper order history.") from exc

    return {
        "environment": "PAPER",
        "source": "Alpaca Paper bracket-order history",
        "realized_pnl_usd": float(realized),
        "unrealized_pnl_usd": float(unrealized) if unrealized is not None else None,
        "open_positions": open_positions,
        "ai_orders": len(ai_orders),
        "closed_trades": closed_trades,
        "winning_trades": wins,
        "losing_trades": losses,
        "latest_ai_action": (
            state.get("activity", [{}])[0].get("message")
            if state.get("activity") else state.get("message", "No AI activity recorded yet.")
        ),
        "notice": "AI-attributed orders placed after this tracker was added; P&L is before fees and may differ from final account results.",
    }


def _activity(conn, message):
    now = datetime.now(timezone.utc)
    conn.execute("INSERT INTO alpaca_paper_activity VALUES(?,?,?)",
                 (uuid.uuid4().hex, now.isoformat(), message[:800]))
    conn.execute("DELETE FROM alpaca_paper_activity WHERE created < ?",
                 ((now - timedelta(days=7)).isoformat(),))


def _record_exit_activity(message):
    """Append exit-manager notes without changing entry-scheduler state."""
    with db() as conn:
        _ensure(conn)
        conn.execute("UPDATE alpaca_paper_auto SET message=? WHERE id=1 AND enabled=1", (message[:800],))
        _activity(conn, message)


def _record(message):
    with db() as conn:
        changed = conn.execute("UPDATE alpaca_paper_auto SET message=? WHERE id=1 AND enabled=1",
                               (message,)).rowcount
        if changed:
            _activity(conn, message)


def _claim(day, reference):
    with db() as conn:
        return conn.execute(
            """UPDATE alpaca_paper_auto SET last_day=?,message=? WHERE id=1 AND enabled=1
               AND (last_day IS NULL OR last_day < ?)""",
            (day, f"Submitting paper bracket. Reference: {reference}", day),
        ).rowcount == 1


def _headers():
    return {header: read_secret(secret) for header, secret in (
        ("APCA-API-KEY-ID", "alpaca_paper_api_key"),
        ("APCA-API-SECRET-KEY", "alpaca_paper_api_secret"),
    )}


def _evaluate_symbol(symbol: str, bars: list[dict], now: datetime) -> tuple[dict, dict | None]:
    row = {"symbol": symbol, "status": "skipped", "score": 0, "rank": None,
           "price": None, "change_5_bars_pct": None, "change_15_bars_pct": None,
           "volume_ratio": None, "resistance": None,
           "reason": "No current-session candles returned by Alpaca IEX."}
    bars = bars[-48:]
    if len(bars) < 24:
        row["reason"] = f"Insufficient completed candles ({len(bars)}/24 minimum)."
        return row, None
    try:
        latest = datetime.fromisoformat(bars[-1]["t"].replace("Z", "+00:00"))
        if not timedelta(minutes=5) <= now - latest <= timedelta(minutes=30):
            row["reason"] = "Latest completed candle is stale or too recent to verify."
            return row, None
        closes = [Decimal(str(bar["c"])) for bar in bars]
        entry = closes[-1].quantize(CENT, rounding=ROUND_DOWN)
        if not entry.is_finite() or entry < Decimal("1"):
            row["reason"] = "Price is invalid or below the $1 scan floor."
            return row, None
        sma10 = sum(closes[-10:]) / Decimal(10)
        change5 = closes[-1] / closes[-6] - 1
        change15 = closes[-1] / closes[-16] - 1
        volumes = [max(Decimal(0), _decimal(bar.get("v"))) for bar in bars]
        baseline_volume = sum(volumes[-21:-1]) / Decimal(max(1, len(volumes[-21:-1])))
        volume_ratio = volumes[-1] / baseline_volume if baseline_volume > 0 else Decimal(0)
        base_levels = _paper_levels(entry)
        if base_levels is None:
            row["reason"] = "Could not calculate a valid stop within the $5 planned-risk cap."
            return row, None
        stop, _, planned_risk = base_levels
        resistance = _resistance_price(bars[:-1], entry, planned_risk)
        row.update({"price": float(entry), "change_5_bars_pct": round(float(change5 * 100), 3),
                    "change_15_bars_pct": round(float(change15 * 100), 3),
                    "volume_ratio": round(float(volume_ratio), 2),
                    "resistance": float(resistance) if resistance is not None else None})
        if entry <= sma10 or change5 <= 0 or change15 <= 0:
            row["reason"] = "Momentum filter failed: price must be above its 10-bar average with positive 5- and 15-bar movement."
            return row, None
        if volume_ratio < Decimal("0.5"):
            row["reason"] = "Recent candle volume is below half the 20-bar average."
            return row, None
        if resistance is None:
            row["reason"] = "No recent swing resistance offers at least 2R reward room."
            return row, None
        room_r = (resistance - entry) / planned_risk
        trend_points = min(20.0, max(0.0, float((entry / sma10 - 1) * 4000)))
        short_points = min(25.0, max(0.0, float(change5 * 1600)))
        medium_points = min(15.0, max(0.0, float(change15 * 800)))
        volume_points = min(15.0, max(0.0, float(volume_ratio * 7.5)))
        room_points = min(15.0, max(0.0, float((room_r - 2) * 7.5 + 5)))
        score = min(100.0, 30.0 + trend_points + short_points + medium_points + volume_points + room_points)
        row.update({"status": "eligible", "score": round(score, 1),
                    "reason": "Momentum, volume and at least 2R room to resistance passed. Score ranks setups; it is not a profit probability."})
        return row, {"entry": entry, "stop": stop, "target": resistance.quantize(CENT, rounding=ROUND_DOWN),
                     "risk": planned_risk, "score": score, "change5": float(change5 * 100),
                     "change15": float(change15 * 100), "volume_ratio": float(volume_ratio),
                     "resistance": resistance}
    except (ArithmeticError, KeyError, TypeError, ValueError):
        row["reason"] = "Candle data could not be normalized."
        return row, None


async def _scan():
    state = await run_in_threadpool(status)
    eastern = ZoneInfo("America/New_York")
    local_now = datetime.now(eastern)
    day = local_now.date().isoformat()
    if not state["enabled"] or state["last_day"] == day:
        return
    safety = await run_in_threadpool(trading_safety_status)
    if safety.get("emergency_stopped"):
        await run_in_threadpool(_record, "Emergency stop is active. Alpaca Paper entries are paused; broker-side exits remain in place.")
        return
    headers = await run_in_threadpool(_headers)
    if not all(headers.values()):
        await run_in_threadpool(_record, "Alpaca Paper credentials are missing.")
        return
    async with httpx.AsyncClient(timeout=12, headers=headers, follow_redirects=False) as client:
        async def get(url, **kwargs):
            response = await client.get(url, **kwargs)
            response.raise_for_status()
            return response.json()

        clock = await get(PAPER + "/v2/clock")
        if clock.get("is_open") is not True:
            await run_in_threadpool(_store_scan, {
                "status": "waiting_market", "scanned_at": datetime.now(timezone.utc).isoformat(),
                "symbols_scanned": 0, "universe_size": len(SCAN_UNIVERSE), "eligible_count": 0,
                "message": "Waiting for the US stock market to open.", "symbols": list(SCAN_UNIVERSE),
                "rows": [], "ranked_candidates": [],
            })
            await run_in_threadpool(_record, "Waiting for the US stock market to open.")
            return
        orders, positions = await asyncio.gather(
            get(PAPER + "/v2/orders", params={"status": "open", "limit": 1}),
            get(PAPER + "/v2/positions"),
        )
        if orders != [] or positions != []:
            await run_in_threadpool(_store_scan, {
                "status": "blocked_exposure", "scanned_at": datetime.now(timezone.utc).isoformat(),
                "symbols_scanned": 0, "universe_size": len(SCAN_UNIVERSE), "eligible_count": 0,
                "message": "Scanning paused: the Alpaca Paper account has an open order or position.",
                "symbols": list(SCAN_UNIVERSE), "rows": [], "ranked_candidates": [],
            })
            await run_in_threadpool(_record, "Waiting until the paper account has no open orders or positions.")
            return
        now = datetime.now(timezone.utc)
        end = now - timedelta(minutes=16)
        session_open = datetime.combine(local_now.date(), datetime_time(9, 30), tzinfo=eastern)
        data = await get("https://data.alpaca.markets/v2/stocks/bars", params={
            "symbols": ",".join(SCAN_UNIVERSE), "timeframe": "5Min", "feed": "iex",
            "start": session_open.isoformat(), "end": end.isoformat(), "limit": 10000,
        })
    bars_by_symbol = data.get("bars", {}) if isinstance(data, dict) else {}
    rows, order_inputs = [], {}
    for symbol in SCAN_UNIVERSE:
        bars = bars_by_symbol.get(symbol, []) if isinstance(bars_by_symbol, dict) else []
        row, setup = _evaluate_symbol(symbol, bars, now)
        rows.append(row)
        if setup:
            order_inputs[symbol] = setup
    ranked = sorted(order_inputs, key=lambda symbol: order_inputs[symbol]["score"], reverse=True)
    rank_by_symbol = {symbol: rank for rank, symbol in enumerate(ranked, 1)}
    for row in rows:
        if row["symbol"] in rank_by_symbol:
            row["rank"] = rank_by_symbol[row["symbol"]]
    rows.sort(key=lambda row: (row.get("rank") or 9999, row["symbol"]))
    snapshot = {
        "status": "scanned", "scanned_at": datetime.now(timezone.utc).isoformat(),
        "symbols_scanned": len(rows), "universe_size": len(SCAN_UNIVERSE),
        "eligible_count": len(ranked), "symbols": list(SCAN_UNIVERSE),
        "message": f"Scanned {len(rows)} symbols; {len(ranked)} passed the entry filters.",
        "rows": rows,
        "ranked_candidates": [{"rank": rank, "symbol": symbol, "score": round(order_inputs[symbol]["score"], 1),
            "price": float(order_inputs[symbol]["entry"]), "change_5_bars_pct": round(order_inputs[symbol]["change5"], 3),
            "change_15_bars_pct": round(order_inputs[symbol]["change15"], 3),
            "volume_ratio": round(order_inputs[symbol]["volume_ratio"], 2),
            "resistance": float(order_inputs[symbol]["resistance"])}
            for rank, symbol in enumerate(ranked[:5], 1)],
    }
    await run_in_threadpool(_store_scan, snapshot)
    if not ranked:
        await run_in_threadpool(_record, f"Scanned {len(rows)} symbols; no setup passed the entry rules. No order was sent.")
        return

    symbol = ranked[0]
    await run_in_threadpool(_record, f"Scanned {len(rows)} stocks. Twelve-agent council reviewing the top-ranked paper candidate: {symbol}.")
    try:
        now = datetime.now(timezone.utc)
        end = now - timedelta(minutes=1)
        start = now - timedelta(days=14)

        async def fetch_interval(client, interval: str, duration: timedelta, freshness: timedelta, limit: int):
            response = await client.get("https://data.alpaca.markets/v2/stocks/bars", headers=headers, params={
                "symbols": symbol, "timeframe": interval, "feed": "iex",
                "start": start.isoformat(), "end": end.isoformat(), "limit": limit,
            })
            response.raise_for_status()
            payload = response.json()
            raw_bars = payload.get("bars", {}).get(symbol, []) if isinstance(payload, dict) else []
            normalized = []
            for bar in raw_bars if isinstance(raw_bars, list) else []:
                try:
                    opened = datetime.fromisoformat(str(bar["t"]).replace("Z", "+00:00"))
                    if opened.tzinfo is None:
                        opened = opened.replace(tzinfo=timezone.utc)
                    if opened + duration > now:
                        continue
                    normalized.append({
                        "time": int(opened.timestamp() * 1000), "open": float(bar["o"]),
                        "high": float(bar["h"]), "low": float(bar["l"]),
                        "close": float(bar["c"]), "volume": float(bar.get("v", 0)),
                        "_opened": opened,
                    })
                except (KeyError, TypeError, ValueError):
                    continue
            normalized.sort(key=lambda candle: candle["time"])
            if not normalized or now - normalized[-1]["_opened"] > freshness:
                raise ValueError(f"Alpaca {interval} candles are stale or unavailable.")
            return normalized[-limit:]

        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            primary, fifteen, hourly = await asyncio.gather(
                fetch_interval(client, "5Min", timedelta(minutes=5), timedelta(minutes=15), 1000),
                fetch_interval(client, "15Min", timedelta(minutes=15), timedelta(minutes=35), 300),
                fetch_interval(client, "1Hour", timedelta(hours=1), timedelta(hours=2), 150),
            )
        def council_bars(bars):
            return [{key: value for key, value in bar.items() if key != "_opened"} for bar in bars]

        candles = council_bars(primary)
        signal = build_signal(symbol, candles)
        signal.update({"source": "Alpaca IEX completed candles", "timeframe": "5Min"})
        if signal.get("side") != "BUY":
            snapshot.update({"status": "council_skipped", "ai_decision": "WAIT", "selected_symbol": symbol,
                             "message": f"Top-ranked candidate {symbol} did not pass the independent BUY signal. No order was made."})
            await run_in_threadpool(_store_scan, snapshot)
            await run_in_threadpool(_record, snapshot["message"])
            return
        ai_base, ai_key, ai_model = await run_in_threadpool(current_ai_config)
        council = await run_council(
            symbol=symbol, timeframe="5Min", candles=candles, signal=signal,
            base_url=ai_base, api_key=ai_key, model=ai_model,
            multi_timeframe_candles={"15Min": council_bars(fifteen), "1Hour": council_bars(hourly)},
            market_type="stock",
            strategy_prompt=await run_in_threadpool(get_auto_trade_strategy_prompt),
        )
        council_summary = {key: council.get(key) for key in (
            "approved", "decision", "supporting_votes", "vote_counts", "completed_agents",
            "vetoes", "average_buy_confidence", "agents", "errors", "evidence_timestamp_ms",
        )}
        approved = bool(council.get("approved")) and not council.get("vetoes")
        reason = (f"12-agent council: {council.get('supporting_votes', 0)}/12 BUY votes; "
                  f"{council.get('completed_agents', 0)}/12 agents completed; "
                  f"{len(council.get('vetoes') or [])} vetoes. "
                  + ("Paper risk checks still apply." if approved else "Consensus failed; no order will be sent."))
        snapshot.update({"status": "council_approved" if approved else "council_rejected",
                         "ai_decision": "BUY" if approved else "WAIT", "selected_symbol": symbol if approved else None,
                         "council": council_summary, "ai_reason": reason,
                         "message": f"{symbol}: {reason}"})
    except Exception as exc:
        snapshot.update({"status": "council_unavailable", "ai_decision": "WAIT", "selected_symbol": None,
                         "council_error": str(exc)[:300],
                         "message": f"Twelve-agent stock review unavailable ({type(exc).__name__}); no order was sent."})
        await run_in_threadpool(_store_scan, snapshot)
        await run_in_threadpool(_record, snapshot["message"])
        return
    await run_in_threadpool(_store_scan, snapshot)
    await run_in_threadpool(_record, snapshot["message"])
    if not approved:
        return
    safety = await run_in_threadpool(trading_safety_status)
    if safety.get("emergency_stopped"):
        await run_in_threadpool(_record, "Emergency stop engaged during council review. No Alpaca Paper entry was submitted.")
        return
    fresh_bars = [{"t": datetime.fromtimestamp(bar["time"] / 1000, timezone.utc).isoformat(),
                   "c": bar["close"], "h": bar["high"], "v": bar["volume"]} for bar in candles]
    fresh_row, fresh_setup = _evaluate_symbol(symbol, fresh_bars, datetime.now(timezone.utc))
    if fresh_setup is None or fresh_row.get("status") != "eligible":
        snapshot.update({"status": "freshness_rejected", "message": f"{symbol} no longer passes the fresh entry filters; no order was sent."})
        await run_in_threadpool(_store_scan, snapshot)
        await run_in_threadpool(_record, snapshot["message"])
        return
    order_inputs[symbol] = fresh_setup
    entry, stop, target, planned_risk = (order_inputs[symbol]["entry"], order_inputs[symbol]["stop"],
                                         order_inputs[symbol]["target"], order_inputs[symbol]["risk"])
    reference = AUTO_ORDER_PREFIX + uuid.uuid5(uuid.NAMESPACE_URL, f"agentforge/alpaca/{day}/{symbol}").hex
    order = AlpacaPaperBracket(symbol=symbol, quantity=1, entry_limit=entry,
                              stop_loss=stop, take_profit=target, client_order_id=reference)
    if not await run_in_threadpool(_claim, day, reference):
        return
    await run_in_threadpool(_record, f"Paper bracket planned for {symbol}: 1 share, entry limit ${order.entry_limit}, "
                            f"initial stop ${order.stop_loss}, resistance target ${order.take_profit}; "
                            f"planned stop risk ${planned_risk} (maximum $5 before gaps/slippage). Reference: {reference}")
    try:
        result = await alpaca_paper_bracket(order)
        message = f"Alpaca Paper acknowledged {symbol}: {result['status']}. Reference: {reference}"
        snapshot.update({"status": "order_submitted", "selected_symbol": symbol,
                         "order_status": result.get("status"), "message": message})
    except Exception:
        message = f"Paper order not confirmed. Check Alpaca using {reference}. The engine will not retry today."
        snapshot.update({"status": "order_unconfirmed", "selected_symbol": symbol, "message": message})
    await run_in_threadpool(_store_scan, snapshot)
    await run_in_threadpool(_record, message)


async def _manage_resistance_exit() -> bool:
    """Arm a broker-side 1% retracement stop after an AI target is reached."""
    state = await run_in_threadpool(status)
    if not state["enabled"]:
        return False
    headers = await run_in_threadpool(_headers)
    if not all(headers.values()):
        return False
    try:
        async with httpx.AsyncClient(timeout=8, headers=headers, follow_redirects=False) as client:
            response = await client.get(PAPER + "/v2/orders", params={
                "status": "all", "limit": 500, "nested": "true",
            })
            response.raise_for_status()
            orders = response.json()
            if not isinstance(orders, list):
                raise ValueError("Unexpected Alpaca order response")
            ai_orders = [order for order in orders if isinstance(order, dict)
                         and str(order.get("client_order_id", "")).startswith(AUTO_ORDER_PREFIX)]
            if not ai_orders:
                return False
            active = []
            for order in ai_orders:
                symbol = str(order.get("symbol", "")).upper()
                if symbol not in SCAN_UNIVERSE:
                    continue
                entry_qty = max(Decimal(0), _decimal(order.get("filled_qty")))
                legs = order.get("legs") if isinstance(order.get("legs"), list) else []
                legs = [leg for leg in legs if isinstance(leg, dict)]
                if entry_qty <= 0:
                    if order.get("status") not in {"filled", "canceled", "rejected", "expired"}:
                        active.append(order)
                    continue
                remaining = entry_qty - sum(
                    (max(Decimal(0), _decimal(leg.get("filled_qty")))
                     for leg in legs if leg.get("status") == "filled"), Decimal(0))
                if remaining <= 0:
                    continue
                active.append(order)
                quote_response = await client.get(
                    f"https://data.alpaca.markets/v2/stocks/{symbol}/trades/latest", params={"feed": "iex"})
                quote_response.raise_for_status()
                quote = _decimal(quote_response.json().get("trade", {}).get("p"))
                if quote <= 0:
                    raise ValueError("Alpaca returned an invalid latest trade")
                take_profit = next((leg for leg in legs
                                    if leg.get("type") == "limit" and leg.get("status") not in
                                    {"filled", "canceled", "rejected", "expired"}), None)
                stop_loss = next((leg for leg in legs
                                  if leg.get("type") in {"stop", "stop_limit"} and leg.get("status") not in
                                  {"filled", "canceled", "rejected", "expired"}), None)
                if not take_profit or not stop_loss:
                    continue
                resistance = _decimal(take_profit.get("limit_price"))
                old_stop = _decimal(stop_loss.get("stop_price"))
                if resistance <= 0 or old_stop <= 0 or quote < resistance:
                    continue
                trailing_stop = (resistance * Decimal("0.99")).quantize(CENT, rounding=ROUND_DOWN)
                if trailing_stop <= old_stop:
                    continue
                patch = await client.patch(PAPER + f"/v2/orders/{stop_loss.get('id')}",
                                           json={"stop_price": str(trailing_stop)})
                patch.raise_for_status()
                verify = await client.get(PAPER + f"/v2/orders/{stop_loss.get('id')}")
                verify.raise_for_status()
                readback = verify.json()
                if _decimal(readback.get("stop_price")) != trailing_stop:
                    await run_in_threadpool(_record_exit_activity,
                        f"Resistance was reached for {symbol}, but Alpaca did not confirm the 1% protective stop update. Existing broker exits remain in place; check Alpaca Paper Orders.")
                    continue
                await run_in_threadpool(_record_exit_activity,
                    f"{symbol} reached resistance ${resistance}. Alpaca confirmed the protective stop was raised to ${trailing_stop}; it will trigger after a 1% pullback from resistance, subject to gaps/slippage.")
            return bool(active)
    except httpx.TimeoutException:
        await run_in_threadpool(_record_exit_activity,
            "Alpaca connection timed out during the paper exit check. No stop update was confirmed. Verify Alpaca Paper Orders if an AI position is open.")
        return False
    except (httpx.HTTPStatusError, httpx.RequestError, ValueError, TypeError, KeyError) as exc:
        await run_in_threadpool(_record_exit_activity,
            f"AI exit check could not confirm broker state ({type(exc).__name__}). No stop update was confirmed. Verify Alpaca Paper Orders if an AI position is open.")
        return False


async def scheduler():
    while True:
        check_again = False
        try:
            check_again = await _manage_resistance_exit()
            await _scan()
        except httpx.TimeoutException:
            await run_in_threadpool(_record, "The market-data or AI signal check timed out. No order was submitted; retrying on the next scan.")
        except httpx.HTTPStatusError as exc:
            await run_in_threadpool(_record, f"Alpaca returned HTTP {exc.response.status_code}. Waiting for the next scan.")
        except Exception:
            try:
                await run_in_threadpool(_record, "Could not complete the paper scan. Waiting for the next scan.")
            except Exception:
                pass
        await asyncio.sleep(30 if check_again else 300)
