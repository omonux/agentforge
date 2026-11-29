"""Opt-in Alpaca Paper stock automation with a durable daily order claim."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import uuid
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .main import ask, db
from .omonux_integrations import read_secret
from .omonux_live_account import (
    MAX_PAPER_PLANNED_RISK_USD,
    AlpacaPaperBracket,
    alpaca_paper_bracket,
)

router = APIRouter(prefix="/api/v1/trading/alpaca-paper-auto")
PAPER = "https://paper-api.alpaca.markets"
SYMBOL = "SPY"
AUTO_ORDER_PREFIX = "af-auto-"
MAX_PLANNED_RISK_USD = MAX_PAPER_PLANNED_RISK_USD
STOP_RISK_FRACTION = Decimal("0.005")
CENT = Decimal("0.01")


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


def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_auto (
        id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
        last_day TEXT, message TEXT NOT NULL DEFAULT 'Waiting for activation'
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_activity (
        id TEXT PRIMARY KEY, created TEXT NOT NULL, message TEXT NOT NULL
    )""")
    conn.execute("INSERT INTO alpaca_paper_auto(id) VALUES(1) ON CONFLICT(id) DO NOTHING")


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
def configure(settings: Settings):
    if settings.enabled and not all(read_secret(f"alpaca_paper_api_{key}") for key in ("key", "secret")):
        raise HTTPException(409, "Connect Alpaca Paper first.")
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
                "status": "all", "limit": 500, "nested": "true", "symbols": SYMBOL,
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
                        "symbol": order.get("symbol", SYMBOL),
                        "quantity": float(remaining),
                        "entry_price": float(entry_price),
                        "client_order_id": order.get("client_order_id"),
                    })

            unrealized: Decimal | None = Decimal(0)
            if open_positions:
                try:
                    position_response = await client.get(PAPER + f"/v2/positions/{SYMBOL}")
                    position_response.raise_for_status()
                    position_data = position_response.json()
                    mark = _decimal(position_data.get("current_price"))
                    if mark <= 0:
                        raise ValueError("Alpaca did not return a valid mark price")
                    for position in open_positions:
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
        "latest_ai_action": state.get("message", "No AI activity recorded yet."),
        "notice": "AI-attributed orders placed after this tracker was added; P&L is before fees and may differ from final account results.",
    }


def _activity(conn, message):
    now = datetime.now(timezone.utc)
    conn.execute("INSERT INTO alpaca_paper_activity VALUES(?,?,?)",
                 (uuid.uuid4().hex, now.isoformat(), message[:800]))
    conn.execute("DELETE FROM alpaca_paper_activity WHERE created < ?",
                 ((now - timedelta(days=7)).isoformat(),))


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


async def _scan():
    state = await run_in_threadpool(status)
    day = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    if not state["enabled"] or state["last_day"] == day:
        return
    headers = await run_in_threadpool(_headers)
    if not all(headers.values()):
        await run_in_threadpool(_record, "Alpaca Paper credentials are missing.")
        return
    async with httpx.AsyncClient(timeout=8, headers=headers, follow_redirects=False) as client:
        async def get(url, **kwargs):
            response = await client.get(url, **kwargs)
            response.raise_for_status()
            return response.json()

        clock = await get(PAPER + "/v2/clock")
        if clock.get("is_open") is not True:
            await run_in_threadpool(_record, "Waiting for the US stock market to open.")
            return
        orders, positions = await asyncio.gather(
            get(PAPER + "/v2/orders", params={"status": "open", "limit": 1}),
            get(PAPER + "/v2/positions"),
        )
        if orders != [] or positions != []:
            await run_in_threadpool(_record, "Waiting until the paper account has no open orders or positions.")
            return
        now = datetime.now(timezone.utc)
        end = now - timedelta(minutes=16)
        data = await get("https://data.alpaca.markets/v2/stocks/bars", params={
            "symbols": SYMBOL, "timeframe": "5Min", "feed": "iex",
            "start": (end - timedelta(days=5)).isoformat(), "end": end.isoformat(),
        })
    bars = data["bars"].get(SYMBOL, [])[-24:]
    if len(bars) < 24:
        await run_in_threadpool(_record, "Waiting for sufficient stock candles.")
        return
    latest = datetime.fromisoformat(bars[-1]["t"].replace("Z", "+00:00"))
    if not timedelta(minutes=5) <= now - latest <= timedelta(minutes=30):
        await run_in_threadpool(_record, "Waiting for recent completed stock candles.")
        return
    closes = [Decimal(str(bar["c"])) for bar in bars]
    entry = closes[-1].quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if not entry.is_finite() or not Decimal("1") <= entry <= Decimal("1000"):
        return
    if entry <= sum(closes[-10:]) / 10 or closes[-1] <= closes[-5]:
        await run_in_threadpool(_record, "WAIT: the paper momentum filter did not pass.")
        return
    await run_in_threadpool(_record, f"{SYMBOL}: momentum passed. Asking the AI to assess completed 5-minute IEX candles.")
    raw = await ask("research", f"Assess this simulated long momentum setup for {SYMBOL}. "
                    f"Completed 5-minute IEX closes in USD: {closes}. "
                    'Return one JSON object only: {"decision":"BUY or WAIT","reason":"one brief evidence-based sentence"}. '
                    "Use WAIT when evidence is mixed. Use only supplied observations.")
    try:
        assessment = json.loads(raw)
        decision = assessment["decision"]
        reason = assessment["reason"]
        if decision not in ("BUY", "WAIT") or not isinstance(reason, str) or not reason.strip():
            raise ValueError("Invalid assessment")
    except (ValueError, TypeError, KeyError):
        await run_in_threadpool(_record, "WAIT: the AI returned an invalid assessment.")
        return
    await run_in_threadpool(_record, f"AI assessment: {decision}. {reason.strip()[:350]}")
    if decision != "BUY":
        return
    reference = AUTO_ORDER_PREFIX + uuid.uuid5(uuid.NAMESPACE_URL, f"agentforge/alpaca/{day}").hex
    levels = _paper_levels(entry)
    if levels is None:
        await run_in_threadpool(_record, "WAIT: could not calculate a valid stop within the $5 planned-risk cap.")
        return
    stop, target, planned_risk = levels
    order = AlpacaPaperBracket(symbol=SYMBOL, quantity=1, entry_limit=entry,
                              stop_loss=stop, take_profit=target, client_order_id=reference)
    if not await run_in_threadpool(_claim, day, reference):
        return
    await run_in_threadpool(_record, f"Paper bracket planned for {SYMBOL}: 1 share, entry limit ${order.entry_limit}, "
                            f"stop loss ${order.stop_loss}, take profit ${order.take_profit}; "
                            f"planned stop risk ${planned_risk} (maximum $5 before gaps/slippage). Reference: {reference}")
    try:
        result = await alpaca_paper_bracket(order)
        message = f"Alpaca Paper acknowledged {SYMBOL}: {result['status']}. Reference: {reference}"
    except Exception:
        message = f"Paper order not confirmed. Check Alpaca using {reference}. The engine will not retry today."
    await run_in_threadpool(_record, message)


async def scheduler():
    while True:
        try:
            await _scan()
        except httpx.HTTPStatusError as exc:
            await run_in_threadpool(_record, f"Alpaca returned HTTP {exc.response.status_code}. Waiting for the next scan.")
        except Exception:
            try:
                await run_in_threadpool(_record, "Could not complete the paper scan. Waiting for the next scan.")
            except Exception:
                pass
        await asyncio.sleep(300)
