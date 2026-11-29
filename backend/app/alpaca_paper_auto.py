"""Opt-in Alpaca Paper stock automation with a durable daily order claim."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
import uuid
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .main import ask, db
from .omonux_integrations import read_secret
from .omonux_live_account import AlpacaPaperBracket, alpaca_paper_bracket

router = APIRouter(prefix="/api/v1/trading/alpaca-paper-auto")
PAPER = "https://paper-api.alpaca.markets"
SYMBOL = "SPY"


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
    reference = "af-paper-" + uuid.uuid5(uuid.NAMESPACE_URL, f"agentforge/alpaca/{day}").hex
    order = AlpacaPaperBracket(symbol=SYMBOL, quantity=1, entry_limit=entry,
                              stop_loss=(entry * Decimal("0.99")).quantize(Decimal("0.01")),
                              take_profit=(entry * Decimal("1.02")).quantize(Decimal("0.01")),
                              client_order_id=reference)
    if not await run_in_threadpool(_claim, day, reference):
        return
    await run_in_threadpool(_record, f"Paper bracket planned for {SYMBOL}: 1 share, entry limit ${order.entry_limit}, "
                            f"stop loss ${order.stop_loss}, take profit ${order.take_profit}. Reference: {reference}")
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
