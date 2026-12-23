"""Opt-in, paper-only Alpaca crypto automation with managed exits.

Alpaca crypto supports simple orders rather than native bracket/OCO orders.
This worker therefore places a broker stop-limit after a confirmed entry fill;
the take-profit is monitored by this service and closes after cancel/read-back
of the stop. This module never uses live-account credentials or endpoints.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from urllib.parse import quote as url_quote

import httpx
from fastapi import APIRouter
from starlette.concurrency import run_in_threadpool

from .omonux_council import run_council
from .omonux_engine import build_signal
def db():
    from .main import db as main_db
    return main_db()


def current_ai_config():
    from .main import current_ai_config as main_ai_config
    return main_ai_config()


def trading_safety_status():
    from .main import trading_safety_status as main_safety_status
    return main_safety_status()


def get_auto_trade_strategy_prompt():
    from .main import get_auto_trade_strategy_prompt as main_strategy_prompt
    return main_strategy_prompt()


def read_secret(name: str):
    from .omonux_integrations import read_secret as read_integration_secret
    return read_integration_secret(name)

router = APIRouter(prefix="/api/v1/trading/alpaca-paper-crypto-auto")
PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets/v1beta3/crypto/us"
UNIVERSE = ("BTC/USD", "ETH/USD", "SOL/USD", "LTC/USD", "BCH/USD", "LINK/USD", "DOGE/USD", "AVAX/USD")
MAX_NOTIONAL_USD = Decimal("100")
MAX_PLANNED_RISK_USD = Decimal("5")
STOP_FRACTION = Decimal("0.015")
CRYPTO_SCAN_CANDLES = 48
CRYPTO_BARS_TOTAL_LIMIT = 500  # Alpaca's bars limit is shared across all requested symbols.


def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_crypto_auto (
        id INTEGER PRIMARY KEY, last_day TEXT,
        message TEXT NOT NULL DEFAULT 'Crypto scanner follows the automatic paper trading control'
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_crypto_snapshot (
        id INTEGER PRIMARY KEY, updated_at TEXT NOT NULL, payload TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS alpaca_paper_crypto_positions (
        id TEXT PRIMARY KEY, symbol TEXT NOT NULL, quantity TEXT NOT NULL,
        entry_price TEXT NOT NULL, stop_price TEXT NOT NULL, target_price TEXT NOT NULL,
        stop_order_id TEXT NOT NULL, exit_order_id TEXT, status TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    conn.execute("INSERT INTO alpaca_paper_crypto_auto(id) VALUES(1) ON CONFLICT(id) DO NOTHING")


def _state():
    with db() as conn:
        _ensure(conn)
        row = dict(conn.execute("SELECT last_day,message FROM alpaca_paper_crypto_auto WHERE id=1").fetchone())
        incidents = [dict(item) for item in conn.execute(
            "SELECT id,symbol,quantity,stop_order_id,exit_order_id FROM alpaca_paper_crypto_positions WHERE status='unprotected' ORDER BY updated_at DESC"
        ).fetchall()]
    if incidents:
        row["unresolved_positions"] = incidents
        row["message"] = (f"URGENT: {len(incidents)} Alpaca Paper crypto position(s) need broker reconciliation. "
                           f"Check {', '.join(item['symbol'] for item in incidents)} in Alpaca Paper Positions and Orders before another trade.")
    from .alpaca_paper_auto import status as stock_auto_status
    row["enabled"] = int(bool(stock_auto_status().get("enabled")))
    if not row["enabled"] and not incidents:
        row["message"] = "Crypto paper scans follow the Automatic paper trading switch above; it is currently off."
    return row


def _activity(message: str):
    with db() as conn:
        _ensure(conn)
        conn.execute("UPDATE alpaca_paper_crypto_auto SET message=? WHERE id=1", (message[:800],))


def _save_snapshot(snapshot: dict):
    with db() as conn:
        _ensure(conn)
        conn.execute("""INSERT INTO alpaca_paper_crypto_snapshot(id,updated_at,payload) VALUES(1,?,?)
            ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at,payload=excluded.payload""",
            (snapshot.get("scanned_at", datetime.now(timezone.utc).isoformat()),
             json.dumps(snapshot, separators=(",", ":"))))


def _save_position(position: dict):
    """Persist an entry before attempting protection so failures remain visible."""
    with db() as conn:
        _ensure(conn)
        conn.execute("""INSERT INTO alpaca_paper_crypto_positions
            (id,symbol,quantity,entry_price,stop_price,target_price,stop_order_id,exit_order_id,status,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET symbol=excluded.symbol,quantity=excluded.quantity,
            entry_price=excluded.entry_price,stop_price=excluded.stop_price,target_price=excluded.target_price,
            stop_order_id=excluded.stop_order_id,exit_order_id=excluded.exit_order_id,
            status=excluded.status,updated_at=excluded.updated_at""",
            (position["id"], position["symbol"], str(position["quantity"]),
             str(position["entry_price"]), str(position["stop_price"]), str(position["target_price"]),
             position.get("stop_order_id") or "", position.get("exit_order_id"), position["status"],
             datetime.now(timezone.utc).isoformat()))


def _headers():
    return {key: read_secret(secret) for key, secret in (
        ("APCA-API-KEY-ID", "alpaca_paper_api_key"),
        ("APCA-API-SECRET-KEY", "alpaca_paper_api_secret"),
    )}


def _d(value) -> Decimal:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else Decimal(0)
    except Exception:
        return Decimal(0)


def _round_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return Decimal(0)
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _canonical(symbol: str) -> str:
    return str(symbol).upper().replace("/", "").replace("-", "")


def _planned_quantity(entry: Decimal, increment: Decimal, min_order_size: Decimal) -> Decimal:
    if entry <= 0 or increment <= 0:
        return Decimal(0)
    risk_per_unit_to_limit = entry * Decimal("0.025")
    quantity = _round_down(min(MAX_NOTIONAL_USD / entry,
                               MAX_PLANNED_RISK_USD / risk_per_unit_to_limit), increment)
    if quantity < min_order_size or quantity * entry < Decimal("1"):
        return Decimal(0)
    return quantity


def _bars_params(symbols: list[str], end: datetime) -> dict:
    """Request a full recent window for every pair within Alpaca's total-row limit."""
    start = end - timedelta(minutes=5 * CRYPTO_SCAN_CANDLES)
    return {
        "symbols": ",".join(symbols),
        "timeframe": "5Min",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "limit": CRYPTO_BARS_TOTAL_LIMIT,
        "sort": "asc",
    }


def _bars_signal(symbol: str, bars: list[dict], now: datetime) -> tuple[dict, dict | None]:
    row = {"symbol": symbol, "status": "skipped", "score": 0, "price": None,
           "change_5_bars_pct": None, "change_15_bars_pct": None,
           "volume_ratio": None, "resistance": None,
           "reason": "No fresh completed Alpaca crypto candles."}
    if not isinstance(bars, list):
        row["reason"] = "Alpaca returned an invalid candle list."
        return row, None
    try:
        completed = []
        for bar in bars:
            opened = datetime.fromisoformat(str(bar["t"]).replace("Z", "+00:00"))
            if opened.tzinfo is None:
                opened = opened.replace(tzinfo=timezone.utc)
            if now - opened >= timedelta(minutes=5):
                completed.append(bar)
        bars = completed
        if len(bars) < 30:
            row["reason"] = f"Insufficient completed candles ({len(bars)}/30 minimum)."
            return row, None
        latest = bars[-1]
        opened = datetime.fromisoformat(str(latest["t"]).replace("Z", "+00:00"))
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=timezone.utc)
        if not timedelta(minutes=5) <= now - opened <= timedelta(minutes=20):
            row["reason"] = "Latest completed crypto candle is stale or still forming."
            return row, None
        closes = [_d(bar["c"]) for bar in bars[-48:]]
        highs = [_d(bar["h"]) for bar in bars[-48:]]
        volumes = [_d(bar.get("v", 0)) for bar in bars[-48:]]
        entry = closes[-1]
        if entry <= 0 or any(value <= 0 for value in closes):
            row["reason"] = "Invalid price data."
            return row, None
        change5 = closes[-1] / closes[-6] - 1
        change15 = closes[-1] / closes[-16] - 1
        sma10 = sum(closes[-10:]) / Decimal(10)
        baseline = sum(volumes[-21:-1]) / Decimal(max(1, len(volumes[-21:-1])))
        volume_ratio = volumes[-1] / baseline if baseline > 0 else Decimal(0)
        resistance = max(highs[-25:-1])
        stop = entry * (Decimal(1) - STOP_FRACTION)
        risk_per_unit = entry - stop
        target = max(resistance, entry + risk_per_unit * Decimal(2))
        row.update({"price": float(entry), "change_5_bars_pct": round(float(change5 * 100), 3),
                    "change_15_bars_pct": round(float(change15 * 100), 3),
                    "volume_ratio": round(float(volume_ratio), 2), "resistance": float(resistance)})
        if entry <= sma10 or change5 <= 0 or change15 <= 0:
            row["reason"] = "Momentum filter failed: price must be above its 10-bar average with positive 5- and 15-bar movement."
            return row, None
        if volume_ratio < Decimal("0.5"):
            row["reason"] = "Recent volume is below half the 20-bar average."
            return row, None
        score = min(100.0, 30 + max(0, float(change5 * 1000)) +
                    max(0, float(change15 * 500)) + min(20, float(volume_ratio * 5)))
        row.update({"status": "eligible", "score": round(score, 1),
                    "reason": "Positive momentum, volume and a 2R-or-better target passed. Score is a ranking, not a profit probability."})
        return row, {"entry": entry, "stop": stop, "target": target, "score": score}
    except (ArithmeticError, KeyError, TypeError, ValueError):
        row["reason"] = "Crypto candle response could not be normalized."
        return row, None


@router.get("")
def status():
    return _state()


@router.get("/universe")
def universe():
    with db() as conn:
        _ensure(conn)
        row = conn.execute("SELECT payload FROM alpaca_paper_crypto_snapshot WHERE id=1").fetchone()
        return json.loads(row["payload"]) if row else {
            "status": "not_scanned", "message": "Crypto paper scanner has not run yet.",
            "symbols": list(UNIVERSE), "symbols_scanned": 0, "eligible_count": 0,
            "rows": [], "ranked_candidates": [],
        }


async def _scan():
    state = await run_in_threadpool(_state)
    if not state["enabled"]:
        return
    day = datetime.now(timezone.utc).date().isoformat()
    if state.get("last_day") == day:
        return
    if (await run_in_threadpool(trading_safety_status)).get("emergency_stopped"):
        await run_in_threadpool(_activity, "Emergency stop is active; no crypto paper entry was considered.")
        return
    headers = await run_in_threadpool(_headers)
    if not all(headers.values()):
        await run_in_threadpool(_activity, "Alpaca Paper API credentials are missing; crypto scan paused.")
        return
    async with httpx.AsyncClient(timeout=12, headers=headers, follow_redirects=False) as client:
        assets_response = await client.get(PAPER + "/v2/assets", params={"asset_class": "crypto"})
        assets_response.raise_for_status()
        assets_data = assets_response.json()
        raw_assets = { _canonical(item.get("symbol")): item for item in assets_data if isinstance(item, dict)
                      and item.get("tradable") is True and item.get("status") == "active"
                      and _canonical(item.get("symbol")) in {_canonical(s) for s in UNIVERSE}}
        asset_info = {_canonical(pair): raw_assets[_canonical(pair)] for pair in UNIVERSE
                      if _canonical(pair) in raw_assets}
        symbols = [asset_info[_canonical(pair)]["symbol"] for pair in UNIVERSE
                   if _canonical(pair) in asset_info]
        if not symbols:
            await run_in_threadpool(_activity, "No configured crypto pair is enabled for this Alpaca Paper account.")
            return
        orders, positions = await asyncio.gather(
            client.get(PAPER + "/v2/orders", params={"status": "open", "limit": 500}),
            client.get(PAPER + "/v2/positions"),
        )
        orders.raise_for_status(); positions.raise_for_status()
        if orders.json() or positions.json():
            await run_in_threadpool(_activity, "Crypto scanner paused while any Alpaca Paper order or position is open; only one account position is allowed at a time.")
            return
        end = datetime.now(timezone.utc) - timedelta(minutes=1)
        bars_response = await client.get(DATA + "/bars", params=_bars_params(symbols, end))
        bars_response.raise_for_status()
        bars_by_symbol = bars_response.json().get("bars", {})
    now = datetime.now(timezone.utc)
    rows, setups = [], {}
    for symbol in symbols:
        row, setup = _bars_signal(symbol, bars_by_symbol.get(symbol, []), now)
        rows.append(row)
        if setup:
            asset = asset_info[_canonical(symbol)]
            increment = _d(asset.get("min_trade_increment") or "0.00000001")
            min_qty = _d(asset.get("min_order_size") or increment)
            # Size against the stop-limit floor, not just its trigger.
            qty = _planned_quantity(setup["entry"], increment, min_qty)
            if qty <= 0:
                row.update({"status": "skipped", "reason": "Minimum crypto order size exceeds the $100 notional or $5 risk cap."})
                continue
            setup["quantity"] = qty
            setups[symbol] = setup
    ranked = sorted(setups, key=lambda item: setups[item]["score"], reverse=True)
    for rank, item in enumerate(ranked, 1):
        next(row for row in rows if row["symbol"] == item)["rank"] = rank
    snapshot = {"status": "scanned", "scanned_at": now.isoformat(), "market": "crypto",
                "symbols": symbols, "symbols_scanned": len(rows), "universe_size": len(symbols),
                "eligible_count": len(ranked), "rows": sorted(rows, key=lambda row:(row.get("rank") or 999, row["symbol"])),
                "ranked_candidates": [{"rank": rank, "symbol": symbol, "score": round(setups[symbol]["score"],1),
                    "price": float(setups[symbol]["entry"]), "stop": float(setups[symbol]["stop"]),
                    "target": float(setups[symbol]["target"]), "quantity": str(setups[symbol]["quantity"])}
                    for rank, symbol in enumerate(ranked[:5], 1)],
                "message": f"Checked {len(rows)} crypto pairs; {len(ranked)} passed the scan rules."}
    await run_in_threadpool(_save_snapshot, snapshot)
    if not ranked:
        await run_in_threadpool(_activity, snapshot["message"] + " No order was sent.")
        return

    symbol = ranked[0]
    bars = bars_by_symbol[symbol]
    candles = []
    for bar in bars:
        try:
            opened = datetime.fromisoformat(str(bar["t"]).replace("Z", "+00:00"))
            if opened.tzinfo is None: opened = opened.replace(tzinfo=timezone.utc)
            candles.append({"time": int(opened.timestamp()*1000), "open":float(bar["o"],),
                            "high":float(bar["h"]), "low":float(bar["l"]),
                            "close":float(bar["c"]), "volume":float(bar.get("v",0))})
        except (KeyError, TypeError, ValueError):
            continue
    ai_base, ai_key, ai_model = await run_in_threadpool(current_ai_config)
    signal = build_signal(symbol.replace("/", ""), candles)
    signal.update({"source":"Alpaca Crypto completed candles", "timeframe":"5Min"})
    if signal.get("side") != "BUY":
        snapshot.update({"status":"signal_wait", "ai_decision":"WAIT", "selected_symbol":None,
                         "message":f"{symbol} passed the ranking scan but failed the independent BUY signal; no order was sent."})
        await run_in_threadpool(_save_snapshot, snapshot); await run_in_threadpool(_activity, snapshot["message"]); return
    try:
        council = await run_council(symbol=symbol, timeframe="5Min", candles=candles,
                                    signal=signal, base_url=ai_base, api_key=ai_key, model=ai_model,
                                    market_type="crypto",
                                    strategy_prompt=await run_in_threadpool(get_auto_trade_strategy_prompt))
    except Exception as exc:
        snapshot.update({"status":"council_unavailable", "ai_decision":"WAIT",
                         "message":f"Crypto AI council unavailable ({type(exc).__name__}); no order was sent."})
        await run_in_threadpool(_save_snapshot, snapshot); await run_in_threadpool(_activity, snapshot["message"]); return
    approved = bool(council.get("approved")) and not council.get("vetoes")
    snapshot.update({"council":{key:council.get(key) for key in ("approved","decision","supporting_votes","completed_agents","vetoes","agents","errors")},
                     "ai_decision":"BUY" if approved else "WAIT", "selected_symbol":symbol if approved else None,
                     "message":f"Crypto council: {council.get('supporting_votes',0)}/12 BUY; {council.get('completed_agents',0)}/12 agents completed; {len(council.get('vetoes') or [])} vetoes."})
    await run_in_threadpool(_save_snapshot, snapshot); await run_in_threadpool(_activity, snapshot["message"])
    if not approved or (await run_in_threadpool(trading_safety_status)).get("emergency_stopped"):
        return
    if not (await run_in_threadpool(_state)).get("enabled"):
        return

    setup = setups[symbol]
    reference = "af-auto-c-" + uuid.uuid4().hex
    with db() as conn:
        _ensure(conn)
        parent = conn.execute("SELECT enabled FROM alpaca_paper_auto WHERE id=1").fetchone()
        if not parent or not parent["enabled"]:
            return
        updated = conn.execute("UPDATE alpaca_paper_crypto_auto SET last_day=?,message=? WHERE id=1 AND (last_day IS NULL OR last_day<?)",
                               (day, "Submitting Alpaca Paper crypto entry.", day)).rowcount
    if not updated:
        return
    entry = None
    stop_order = None
    order_id = reference
    filled_qty = Decimal(0)
    fill_price = Decimal(0)
    stop = Decimal(0)
    target = Decimal(0)
    stop_id = ""
    try:
        # Recheck immediately before broker submission; the earlier scan check may be stale.
        if (await run_in_threadpool(trading_safety_status)).get("emergency_stopped"):
            await run_in_threadpool(_activity, "Emergency stop engaged before crypto order submission; no order was sent.")
            return
        async with httpx.AsyncClient(timeout=10, headers=headers, follow_redirects=False) as client:
            entry_response = await client.post(PAPER + "/v2/orders", json={
                "symbol":symbol, "qty":str(setup["quantity"]), "side":"buy", "type":"market",
                "time_in_force":"gtc", "client_order_id":reference,
            })
            entry_response.raise_for_status(); entry = entry_response.json()
            order_id = entry["id"]
            for _ in range(12):
                await asyncio.sleep(1)
                check = await client.get(PAPER + f"/v2/orders/{order_id}")
                check.raise_for_status(); entry = check.json()
                if entry.get("status") in {"filled","canceled","rejected","expired"}:
                    break
            if entry.get("status") not in {"filled","partially_filled"} or _d(entry.get("filled_qty")) <= 0:
                if entry.get("status") not in {"canceled","rejected","expired"}:
                    cancel = await client.delete(PAPER + f"/v2/orders/{order_id}")
                    if cancel.status_code not in (200, 204): cancel.raise_for_status()
                await run_in_threadpool(_activity, f"{symbol} crypto entry did not fill promptly; canceled or awaiting reconciliation. No repeat entry today.")
                return
            if entry.get("status") == "partially_filled":
                cancel = await client.delete(PAPER + f"/v2/orders/{order_id}")
                if cancel.status_code not in (200, 204): cancel.raise_for_status()
                cancel_check = await client.get(PAPER + f"/v2/orders/{order_id}")
                cancel_check.raise_for_status()
                entry = cancel_check.json()
                if entry.get("status") not in {"canceled", "filled", "partially_filled"}:
                    raise ValueError("Partial crypto entry remainder was not confirmed canceled.")
            filled_qty = _d(entry.get("filled_qty"))
            fill_price = _d(entry.get("filled_avg_price"))
            step = _d(asset_info[_canonical(symbol)].get("price_increment") or "0.01")
            stop = _round_down(fill_price * (Decimal(1)-STOP_FRACTION), step)
            # Keep the stop-limit's displayed limit inside the $5 risk budget.
            limit_price = _round_down(fill_price * Decimal("0.975"), step)
            target = _round_down(max(setup["target"], fill_price + (fill_price-stop)*2), step)
            if fill_price <= 0 or (fill_price-limit_price)*filled_qty > MAX_PLANNED_RISK_USD:
                raise ValueError("Fill price or planned crypto stop risk is outside the $5 cap.")
            # Save the filled exposure before sending the separate stop order.
            # If the next request times out, the scheduler and dashboard can
            # still see that an entry exists and must be reconciled.
            await run_in_threadpool(_save_position, {
                "id": order_id, "symbol": symbol, "quantity": filled_qty,
                "entry_price": fill_price, "stop_price": stop, "target_price": target,
                "stop_order_id": "", "status": "unprotected",
            })
            stop_id = "af-auto-x-" + uuid.uuid4().hex
            stop_response = await client.post(PAPER + "/v2/orders", json={
                "symbol":symbol, "qty":str(filled_qty), "side":"sell", "type":"stop_limit",
                "time_in_force":"gtc", "stop_price":str(stop), "limit_price":str(limit_price),
                "client_order_id":stop_id,
            })
            stop_response.raise_for_status(); stop_order = stop_response.json()
            await run_in_threadpool(_save_position, {
                "id": order_id, "symbol": symbol, "quantity": filled_qty,
                "entry_price": fill_price, "stop_price": stop, "target_price": target,
                "stop_order_id": stop_order.get("id") or "", "status": "unprotected",
            })
            verify = await client.get(PAPER + f"/v2/orders/{stop_order['id']}")
            verify.raise_for_status(); verified = verify.json()
            if (verified.get("status") not in {"new", "accepted", "pending_new", "held"}
                    or _d(verified.get("qty")) != filled_qty
                    or _d(verified.get("stop_price")) != stop
                    or _d(verified.get("limit_price")) != limit_price):
                raise ValueError("Alpaca did not confirm the crypto stop-limit levels by read-back.")
            await run_in_threadpool(_save_position, {
                "id": order_id, "symbol": symbol, "quantity": filled_qty,
                "entry_price": fill_price, "stop_price": stop, "target_price": target,
                "stop_order_id": verified["id"], "status": "open",
            })
            message = (f"Alpaca Paper filled {symbol} crypto entry at ${fill_price}; broker stop-limit confirmed at ${stop}/${limit_price}; "
                       f"target ${target} is monitored by the service. Planned stop risk ≤ $5; gaps and stop-limit non-fills can exceed it.")
            await run_in_threadpool(_activity, message)
            snapshot.update({"status":"order_protected","message":message,"order_id":order_id})
            await run_in_threadpool(_save_snapshot, snapshot)
    except Exception as exc:
        # Do not issue a second market sell when the first stop/close request
        # may already be working. Preserve the known broker IDs and make the
        # unresolved exposure explicit for reconciliation.
        try:
            async with httpx.AsyncClient(timeout=5, headers=headers, follow_redirects=False) as client:
                if order_id:
                    entry_check = await client.get(PAPER + f"/v2/orders/{order_id}")
                    if entry_check.status_code == 200:
                        entry = entry_check.json()
                if stop_id and not stop_order:
                    stop_check = await client.get(PAPER + "/v2/orders:by_client_order_id",
                                                  params={"client_order_id": stop_id})
                    if stop_check.status_code == 200:
                        stop_order = stop_check.json()
        except Exception:
            pass
        filled_qty = max(filled_qty, _d((entry or {}).get("filled_qty")))
        fill_price = max(fill_price, _d((entry or {}).get("filled_avg_price")))
        if filled_qty > 0:
            if fill_price <= 0:
                fill_price = setup["entry"]
            if stop <= 0:
                stop = _round_down(fill_price * (Decimal(1)-STOP_FRACTION), _d(asset_info[_canonical(symbol)].get("price_increment") or "0.01"))
            if target <= 0:
                target = setup["target"]
        stop_broker_id = (stop_order or {}).get("id")
        if filled_qty > 0:
            try:
                await run_in_threadpool(_save_position, {
                    "id": order_id, "symbol": symbol, "quantity": filled_qty,
                    "entry_price": fill_price, "stop_price": stop, "target_price": target,
                    "stop_order_id": stop_broker_id or "", "status": "unprotected",
                })
            except Exception:
                pass
        message = (f"URGENT: Alpaca Paper entry/protection is unresolved for {symbol}. "
                   f"Entry order {order_id}; stop order {stop_broker_id or 'not confirmed'}; "
                   f"filled quantity {filled_qty}. AgentForge did not confirm a close. "
                   "Check Alpaca Paper Positions and Orders before any new trade.")
        await run_in_threadpool(_activity, f"{message} Error: {type(exc).__name__}.")
        snapshot.update({"status":"order_unconfirmed","message":message,
                         "order_id":order_id,"stop_order_id":stop_broker_id,
                         "filled_qty":str(filled_qty),"incident":"unresolved_paper_exposure"})
        await run_in_threadpool(_save_snapshot, snapshot)


async def _manage_exits():
    with db() as conn:
        _ensure(conn)
        positions = [dict(row) for row in conn.execute("SELECT * FROM alpaca_paper_crypto_positions WHERE status IN ('open','closing','unprotected')").fetchall()]
    if not positions:
        return False
    headers = await run_in_threadpool(_headers)
    if not all(headers.values()):
        return True
    async with httpx.AsyncClient(timeout=8, headers=headers, follow_redirects=False) as client:
        for position in positions:
            try:
                # An entry can fill even when stop placement times out. If no
                # stop ID was acknowledged, reconcile the broker position and
                # open sell orders before submitting one idempotent paper close.
                if position["status"] == "unprotected" and not position.get("stop_order_id"):
                    encoded_symbol = url_quote(position["symbol"], safe="")
                    pos_resp = await client.get(PAPER + f"/v2/positions/{encoded_symbol}")
                    if pos_resp.status_code == 404:
                        with db() as conn:
                            conn.execute("UPDATE alpaca_paper_crypto_positions SET status='closed',updated_at=? WHERE id=?",
                                         (datetime.now(timezone.utc).isoformat(),position["id"]))
                        await run_in_threadpool(_activity, f"Reconciliation found no remaining Alpaca Paper {position['symbol']} position; incident marked closed.")
                        continue
                    pos_resp.raise_for_status(); broker_position = pos_resp.json()
                    pending = await client.get(PAPER + "/v2/orders", params={"status":"open","symbols":position["symbol"],"limit":500})
                    pending.raise_for_status()
                    sell_orders = [item for item in pending.json() if item.get("side") == "sell"]
                    if sell_orders:
                        await run_in_threadpool(_activity, f"URGENT: {position['symbol']} has an unresolved Alpaca Paper position and an open sell order; checking again without duplicating the order.")
                        continue
                    recovery_client_id = "af-crypto-recover-" + str(position["id"]).replace("-", "")[:24]
                    existing = await client.get(PAPER + "/v2/orders:by_client_order_id",
                                                params={"client_order_id":recovery_client_id})
                    if existing.status_code == 200:
                        close_data = existing.json()
                    elif existing.status_code == 404:
                        close = await client.post(PAPER + "/v2/orders", json={
                            "symbol":position["symbol"], "qty":broker_position.get("qty"),
                            "side":"sell", "type":"market", "time_in_force":"gtc",
                            "client_order_id":recovery_client_id,
                        })
                        close.raise_for_status(); close_data = close.json()
                    else:
                        existing.raise_for_status(); close_data = existing.json()
                    with db() as conn:
                        conn.execute("UPDATE alpaca_paper_crypto_positions SET status='closing',exit_order_id=?,updated_at=? WHERE id=?",
                                     (close_data["id"],datetime.now(timezone.utc).isoformat(),position["id"]))
                    await run_in_threadpool(_activity, f"URGENT: protection was not confirmed for {position['symbol']}; one idempotent Alpaca Paper emergency close is being reconciled as order {close_data['id']}.")
                    continue
                stop_resp = await client.get(PAPER + f"/v2/orders/{position['stop_order_id']}")
                stop_resp.raise_for_status(); stop = stop_resp.json()
                if stop.get("status") == "filled":
                    with db() as conn: conn.execute("UPDATE alpaca_paper_crypto_positions SET status='closed',updated_at=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),position["id"]))
                    await run_in_threadpool(_activity, f"Alpaca Paper crypto stop-limit filled for {position['symbol']}; position closed by broker.")
                    continue
                encoded_symbol = url_quote(position["symbol"], safe="")
                pos_resp = await client.get(PAPER + f"/v2/positions/{encoded_symbol}")
                if pos_resp.status_code == 404:
                    with db() as conn: conn.execute("UPDATE alpaca_paper_crypto_positions SET status='closed',updated_at=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),position["id"]))
                    continue
                pos_resp.raise_for_status(); broker_position = pos_resp.json()
                quote_resp = await client.get(DATA + "/latest/trades", params={"symbols":position["symbol"]})
                quote_resp.raise_for_status(); quote = _d(quote_resp.json().get("trades",{}).get(position["symbol"],{}).get("p"))
                if quote <= 0:
                    continue
                stop_active = stop.get("status") not in {"filled", "canceled", "rejected", "expired"}
                if position["status"] == "unprotected" and stop_active:
                    stop_matches = (_d(stop.get("qty")) == _d(position["quantity"])
                                    and _d(stop.get("stop_price")) == _d(position["stop_price"]))
                    if stop_matches:
                        with db() as conn:
                            conn.execute("UPDATE alpaca_paper_crypto_positions SET status='open',updated_at=? WHERE id=?",
                                         (datetime.now(timezone.utc).isoformat(),position["id"]))
                        position["status"] = "open"
                    else:
                        cancel = await client.delete(PAPER + f"/v2/orders/{position['stop_order_id']}")
                        if cancel.status_code not in (200,204): cancel.raise_for_status()
                        verify = await client.get(PAPER + f"/v2/orders/{position['stop_order_id']}")
                        verify.raise_for_status(); stop = verify.json()
                        if stop.get("status") not in {"canceled","rejected","expired"}:
                            await run_in_threadpool(_activity, f"URGENT: broker stop levels for {position['symbol']} did not match the saved risk plan; cancellation is not confirmed, so no duplicate close was sent.")
                            continue
                        stop_active = False
                target_hit = quote >= _d(position["target_price"])
                if not target_hit and stop_active:
                    continue
                if stop_active:
                    cancel = await client.delete(PAPER + f"/v2/orders/{position['stop_order_id']}")
                    if cancel.status_code not in (200,204): cancel.raise_for_status()
                    verify = await client.get(PAPER + f"/v2/orders/{position['stop_order_id']}")
                    verify.raise_for_status(); stop = verify.json()
                    if stop.get("status") not in {"canceled","rejected","expired"}:
                        continue
                if position.get("exit_order_id"):
                    exit_resp=await client.get(PAPER+f"/v2/orders/{position['exit_order_id']}")
                    exit_resp.raise_for_status(); exit_order=exit_resp.json()
                    if exit_order.get("status")=="filled":
                        with db() as conn: conn.execute("UPDATE alpaca_paper_crypto_positions SET status='closed',updated_at=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),position["id"]))
                        continue
                    if exit_order.get("status") not in {"canceled","rejected","expired"}:
                        continue
                exit_id="af-auto-x-"+uuid.uuid4().hex
                close=await client.post(PAPER+"/v2/orders",json={"symbol":position["symbol"],"qty":broker_position.get("qty"),
                    "side":"sell","type":"market","time_in_force":"gtc","client_order_id":exit_id})
                close.raise_for_status(); data=close.json()
                with db() as conn:
                    conn.execute("UPDATE alpaca_paper_crypto_positions SET status='closing',exit_order_id=?,updated_at=? WHERE id=?",
                                 (data["id"],datetime.now(timezone.utc).isoformat(),position["id"]))
                reason = "reached its crypto paper target" if target_hit else "lost its active protective stop"
                await run_in_threadpool(_activity, f"{position['symbol']} {reason}; broker stop state was checked before market exit submission.")
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                await run_in_threadpool(_activity, f"Could not confirm broker state for {position['symbol']} crypto exit. Existing stop order remains the fallback; check Alpaca Paper Orders.")
    return True


async def scheduler():
    while True:
        active = False
        try:
            active = await _manage_exits()
            await _scan()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await run_in_threadpool(_activity, f"Crypto paper cycle failed ({type(exc).__name__}); retrying.")
        await asyncio.sleep(30 if active else 300)
