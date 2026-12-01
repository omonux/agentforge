"""Explicitly confirmed, risk-capped Bybit V5 testnet execution.

This module is deliberately pinned to the Bybit TESTNET host and reads only the
encrypted testnet credential names. It never reads or routes to LIVE keys.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .main import db, stamp
from .omonux_integrations import read_secret

router = APIRouter(prefix="/api/v1/trading/bybit-testnet", tags=["Bybit Testnet Execution"])
HOST = "https://api-testnet.bybit.com"
RECV = "5000"
MAX_NOTIONAL = Decimal("25")
MAX_RISK = Decimal("5")
MAX_DAILY_ENTRIES = 1


def ensure_tables():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS bybit_testnet_previews(
            id TEXT PRIMARY KEY, symbol TEXT NOT NULL, side TEXT NOT NULL, qty TEXT NOT NULL,
            reference_price TEXT NOT NULL, stop_loss TEXT NOT NULL, take_profit TEXT NOT NULL,
            notional TEXT NOT NULL, risk_usdt TEXT NOT NULL, expires_at INTEGER NOT NULL,
            state TEXT NOT NULL, created_at TEXT NOT NULL, confirmation TEXT NOT NULL,
            order_id TEXT, order_link_id TEXT, result TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS bybit_testnet_state(
            id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0,
            updated TEXT NOT NULL)""")
        conn.execute("INSERT OR IGNORE INTO bybit_testnet_state(id,enabled,updated) VALUES(1,0,?)", (stamp(),))
        conn.execute("""CREATE TABLE IF NOT EXISTS bybit_testnet_daily_gate(
            trading_day TEXT PRIMARY KEY, preview_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)""")


def dec(value, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(400, f"Invalid {label}.")
    if not result.is_finite():
        raise HTTPException(400, f"Invalid {label}.")
    return result


def keys():
    key, secret = read_secret("bybit_api_key"), read_secret("bybit_api_secret")
    if not key or not secret:
        raise HTTPException(409, "Save Bybit TESTNET API credentials in Connect API first. Do not use LIVE keys.")
    return key, secret


def signature(secret: str, timestamp: str, key: str, payload: str) -> str:
    return hmac.new(secret.encode(), (timestamp + key + RECV + payload).encode(), hashlib.sha256).hexdigest()


async def request(method: str, path: str, key: str, secret: str, params=None, body=None, private=True):
    params, body = params or {}, body or {}
    timestamp = str(int(time.time() * 1000))
    query = urlencode(sorted((str(k), str(v)) for k, v in params.items()))
    body_text = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    headers = {"Content-Type": "application/json"}
    if private:
        payload = query if method == "GET" else body_text
        headers.update({
            "X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": RECV,
            "X-BAPI-SIGN": signature(secret, timestamp, key, payload),
            "X-BAPI-SIGN-TYPE": "2",
        })
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            if method == "GET":
                response = await client.get(HOST + path, params=params, headers=headers)
            else:
                response = await client.post(HOST + path, content=body_text, headers=headers)
        if response.status_code in (403, 429):
            raise HTTPException(503, "Bybit testnet rate limit or temporary access cooldown. The order was not retried; wait before checking status again.")
        response.raise_for_status()
        data = response.json()
        if data.get("retCode", 0) != 0:
            raise HTTPException(502, "Bybit testnet rejected the request. Check the testnet key, trading permissions, symbol and account state.")
        return data.get("result", {})
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Bybit testnet request could not be confirmed. Check testnet order history before retrying.")


async def require_testnet_trade_permissions(key: str, secret: str):
    info = await request("GET", "/v5/user/query-api", key, secret)
    permissions = info.get("permissions")
    if not isinstance(permissions, dict) or bool(info.get("readOnly")):
        raise HTTPException(403, "Bybit testnet key permissions are missing or read-only.")
    contract = permissions.get("ContractTrade", [])
    if not isinstance(contract, list) or "Order" not in contract or "Position" not in contract:
        raise HTTPException(403, "Enable ContractTrade order and position permissions on this TESTNET key.")
    if any("Withdraw" in str(scope) or any("Withdraw" in str(item) for item in (value if isinstance(value, list) else [value]))
           for scope, value in permissions.items()):
        raise HTTPException(403, "Remove withdrawal permission from the Bybit testnet API key.")
    return {"read_only": False, "contract_trade": True, "withdrawal_permission_detected": False}


class OrderPreview(BaseModel):
    symbol: str = Field(min_length=5, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    side: str
    quantity: Decimal = Field(gt=0, max_digits=24, decimal_places=12)
    stop_loss: Decimal = Field(gt=0, max_digits=24, decimal_places=12)
    take_profit: Decimal = Field(gt=0, max_digits=24, decimal_places=12)


class ConfirmOrder(BaseModel):
    preview_id: str = Field(min_length=36, max_length=36)
    confirmation: str = Field(min_length=15, max_length=90)


class EnableTestnet(BaseModel):
    enabled: bool


def day_start():
    return datetime.now(timezone.utc).date().isoformat()


@router.get("/status")
async def status():
    ensure_tables()
    with db() as conn:
        state = conn.execute("SELECT enabled,updated FROM bybit_testnet_state WHERE id=1").fetchone()
        recent = conn.execute("SELECT id,symbol,side,qty,reference_price,stop_loss,take_profit,risk_usdt,state,created_at,order_id FROM bybit_testnet_previews ORDER BY created_at DESC LIMIT 10").fetchall()
    base = {"enabled": bool(state["enabled"]), "updated": state["updated"],
            "exchange": "Bybit V5 Testnet", "host": HOST,
            "order_mode": "Explicitly confirmed one-off testnet orders; no unattended scheduler",
            "limits": {"max_notional_usdt": str(MAX_NOTIONAL), "max_planned_loss_usdt": str(MAX_RISK), "max_entries_per_utc_day": MAX_DAILY_ENTRIES, "max_open_positions": 1},
            "orders": [dict(row) for row in recent]}
    try:
        key, secret = keys()
        perms = await require_testnet_trade_permissions(key, secret)
        wallet = await request("GET", "/v5/account/wallet-balance", key, secret, {"accountType": "UNIFIED"})
        positions = await request("GET", "/v5/position/list", key, secret, {"category": "linear", "settleCoin": "USDT"})
        open_positions = [p for p in positions.get("list", []) if dec(p.get("size", "0"), "position size") > 0]
        return {**base, "connected": True, "permissions": perms,
                "account_type": "UNIFIED testnet", "positions": open_positions,
                "position_count": len(open_positions), "balances": wallet.get("list", []),
                "notice": "Testnet balances only. Testnet orders use simulated funds, not real money."}
    except HTTPException as exc:
        return {**base, "connected": False, "error": exc.detail, "positions": [], "position_count": None}


@router.put("/enabled")
def set_enabled(config: EnableTestnet):
    ensure_tables()
    # The switch is an explicit execution acknowledgment. No scheduler is attached in this version.
    with db() as conn:
        conn.execute("UPDATE bybit_testnet_state SET enabled=?,updated=? WHERE id=1", (int(config.enabled), stamp()))
    return {"enabled": config.enabled, "message": "Testnet order confirmation enabled." if config.enabled else "Bybit testnet order confirmation disabled.",
            "scope": "Bybit testnet only; every order still requires a per-order typed confirmation."}


@router.post("/preview")
async def preview(order: OrderPreview):
    ensure_tables()
    side, symbol = order.side.upper(), order.symbol.upper()
    if side not in ("BUY", "SELL") or not symbol.endswith("USDT"):
        raise HTTPException(400, "Use BUY or SELL with a USDT linear contract symbol, such as BTCUSDT.")
    key, secret = keys()
    await require_testnet_trade_permissions(key, secret)
    positions = await request("GET", "/v5/position/list", key, secret, {"category": "linear", "settleCoin": "USDT"})
    if any(dec(p.get("size", "0"), "position size") > 0 for p in positions.get("list", [])):
        raise HTTPException(409, "A Bybit testnet linear position is already open. Close or reconcile it before requesting another preview.")
    ticker_result = await request("GET", "/v5/market/tickers", key, secret, {"category": "linear", "symbol": symbol}, private=False)
    instrument_result = await request("GET", "/v5/market/instruments-info", key, secret, {"category": "linear", "symbol": symbol}, private=False)
    ticker = next(iter(ticker_result.get("list", [])), None)
    instrument = next(iter(instrument_result.get("list", [])), None)
    if not ticker or not instrument or instrument.get("status") != "Trading":
        raise HTTPException(400, "That USDT perpetual contract is unavailable or not trading on Bybit testnet.")
    price = dec(ticker.get("lastPrice"), "last price")
    lot, price_filter = instrument.get("lotSizeFilter", {}), instrument.get("priceFilter", {})
    step = dec(lot.get("qtyStep", "0.00000001"), "quantity step")
    tick = dec(price_filter.get("tickSize", "0.00000001"), "price tick")
    qty = (order.quantity / step).to_integral_value(rounding=ROUND_DOWN) * step
    if qty < dec(lot.get("minOrderQty", "0"), "minimum quantity"):
        raise HTTPException(400, "Quantity is below the contract minimum after step rounding.")
    maximum = dec(lot.get("maxMktOrderQty", lot.get("maxOrderQty", "0")), "maximum quantity")
    if maximum > 0 and qty > maximum:
        raise HTTPException(400, "Quantity is above the contract market-order maximum.")
    stop = (order.stop_loss / tick).to_integral_value(rounding=ROUND_DOWN if side == "BUY" else ROUND_UP) * tick
    target = (order.take_profit / tick).to_integral_value(rounding=ROUND_UP if side == "BUY" else ROUND_DOWN) * tick
    if (side == "BUY" and not stop < price < target) or (side == "SELL" and not target < price < stop):
        raise HTTPException(400, "For BUY, stop < current price < target; for SELL, target < current price < stop.")
    risk = abs(price - stop) * qty
    notional = price * qty
    if risk <= 0 or risk > MAX_RISK:
        raise HTTPException(400, f"Planned stop loss must be no more than {MAX_RISK} USDT before fees or gaps.")
    if notional > MAX_NOTIONAL:
        raise HTTPException(400, f"Notional must be no more than {MAX_NOTIONAL} USDT; no leverage above 1x is allowed by this planner.")
    min_amt = dec(lot.get("minNotionalValue", "0"), "minimum notional")
    if notional < min_amt:
        raise HTTPException(400, f"Notional is below this contract's minimum ({min_amt} USDT).")
    today = day_start()
    with db() as conn:
        used = conn.execute("SELECT 1 FROM bybit_testnet_daily_gate WHERE trading_day=?", (today,)).fetchone()
    if used:
        raise HTTPException(409, "The one-entry-per-UTC-day testnet cap has been reached.")
    preview_id = str(uuid.uuid4())
    expires = int(time.time()) + 60
    confirmation = f"CONFIRM TESTNET {side} {symbol}"
    with db() as conn:
        conn.execute("INSERT INTO bybit_testnet_previews(id,symbol,side,qty,reference_price,stop_loss,take_profit,notional,risk_usdt,expires_at,state,created_at,confirmation) VALUES(?,?,?,?,?,?,?,?,?,?,'pending',?,?)",
                     (preview_id, symbol, side, str(qty), str(price), str(stop), str(target), str(notional), str(risk), expires, stamp(), confirmation))
    return {"preview_id": preview_id, "exchange": "Bybit V5 Testnet", "symbol": symbol, "side": side,
            "quantity": str(qty), "reference_price": str(price), "stop_loss": str(stop), "take_profit": str(target),
            "notional_usdt": str(notional), "planned_loss_usdt": str(risk), "leverage": "1x",
            "order_type": "Market with exchange-attached full-position stop and target", "expires_at": expires,
            "confirmation_text": confirmation,
            "warning": "Testnet only. Estimated stop loss excludes fees, slippage and gaps. A stop cannot guarantee a maximum realized loss."}


@router.post("/place")
async def place(order: ConfirmOrder):
    ensure_tables()
    with db() as conn:
        state = conn.execute("SELECT enabled FROM bybit_testnet_state WHERE id=1").fetchone()
        preview_row = conn.execute("SELECT * FROM bybit_testnet_previews WHERE id=?", (order.preview_id,)).fetchone()
    if not state or not state["enabled"]:
        raise HTTPException(423, "Enable the Bybit testnet order switch before submitting a confirmed test order.")
    if not preview_row or preview_row["state"] != "pending":
        raise HTTPException(404, "A pending Bybit testnet order preview was not found.")
    if int(time.time()) > int(preview_row["expires_at"]):
        with db() as conn:
            conn.execute("UPDATE bybit_testnet_previews SET state='expired' WHERE id=? AND state='pending'", (order.preview_id,))
        raise HTTPException(410, "Preview expired. Request and review a fresh preview.")
    if order.confirmation != preview_row["confirmation"]:
        raise HTTPException(400, f'Type exactly "{preview_row["confirmation"]}" to confirm.')
    # Reserve before the network call. If it times out, reconcile by client order id; never replay.
    order_link_id = "af-tst-" + uuid.uuid4().hex[:20]
    with db() as conn:
        changed = conn.execute("UPDATE bybit_testnet_previews SET state='submitting',order_link_id=? WHERE id=? AND state='pending'", (order_link_id, order.preview_id)).rowcount
    if not changed:
        raise HTTPException(409, "This preview is already being submitted or has already been used.")
    try:
        key, secret = keys()
        await require_testnet_trade_permissions(key, secret)
        positions = await request("GET", "/v5/position/list", key, secret,
                                  params={"category": "linear", "settleCoin": "USDT"})
        if any(dec(p.get("size", "0"), "position size") > 0 for p in positions.get("list", [])):
            raise HTTPException(409, "A Bybit linear position is already open. The order was not sent.")
        # Persist a 1x setting before opening. Bybit documents equal buy/sell leverage in one-way mode.
        await request("POST", "/v5/position/set-leverage", key, secret, body={
            "category": "linear", "symbol": preview_row["symbol"], "buyLeverage": "1", "sellLeverage": "1"})
        payload = {"category": "linear", "symbol": preview_row["symbol"],
                   "side": "Buy" if preview_row["side"] == "BUY" else "Sell", "orderType": "Market",
                   "qty": preview_row["qty"], "positionIdx": 0, "orderLinkId": order_link_id,
                   "takeProfit": preview_row["take_profit"], "stopLoss": preview_row["stop_loss"],
                   "tpslMode": "Full", "tpOrderType": "Market", "slOrderType": "Market",
                   "tpTriggerBy": "MarkPrice", "slTriggerBy": "MarkPrice"}
        # Unique day key closes the race between concurrent previews/place calls.
        with db() as conn:
            reserved = conn.execute("INSERT INTO bybit_testnet_daily_gate(trading_day,preview_id,created_at) VALUES(?,?,?) ON CONFLICT(trading_day) DO NOTHING",
                                    (day_start(), order.preview_id, stamp())).rowcount
        if not reserved:
            raise HTTPException(409, "The one-entry-per-UTC-day testnet cap has already been used.")
        result = await request("POST", "/v5/order/create", key, secret, body=payload)
        exchange_order_id = result.get("orderId")
        if not exchange_order_id:
            raise HTTPException(502, "Bybit did not return an order ID; check testnet order history before retrying.")
        # Place-order acknowledgements are asynchronous. Reconcile on the exchange;
        # if a filled position lacks either attached exit, install both and verify.
        position = None
        protection_verified = False
        for _ in range(3):
            await asyncio.sleep(0.6)
            positions = await request("GET", "/v5/position/list", key, secret,
                                      {"category": "linear", "symbol": preview_row["symbol"]})
            position = next((p for p in positions.get("list", [])
                             if dec(p.get("size", "0"), "position size") > 0), None)
            if position:
                expected_sl = dec(preview_row["stop_loss"], "stop loss")
                expected_tp = dec(preview_row["take_profit"], "take profit")
                if dec(position.get("stopLoss", "0"), "broker stop") == expected_sl and dec(position.get("takeProfit", "0"), "broker target") == expected_tp:
                    protection_verified = True
                else:
                    try:
                        await request("POST", "/v5/position/trading-stop", key, secret, body={
                            "category": "linear", "symbol": preview_row["symbol"], "positionIdx": 0,
                            "tpslMode": "Full", "stopLoss": str(expected_sl), "takeProfit": str(expected_tp),
                            "slTriggerBy": "MarkPrice", "tpTriggerBy": "MarkPrice",
                            "slOrderType": "Market", "tpOrderType": "Market"})
                        verify = await request("GET", "/v5/position/list", key, secret,
                                               {"category": "linear", "symbol": preview_row["symbol"]})
                        position = next((p for p in verify.get("list", [])
                                         if dec(p.get("size", "0"), "position size") > 0), None)
                        protection_verified = bool(position and
                            dec(position.get("stopLoss", "0"), "broker stop") == expected_sl and
                            dec(position.get("takeProfit", "0"), "broker target") == expected_tp)
                    except HTTPException:
                        protection_verified = False
                break
        emergency_close_confirmed = False
        if position and not protection_verified:
            # Testnet-only fail-safe: close with reduce-only; never add exposure.
            await request("POST", "/v5/order/create", key, secret, body={
                "category": "linear", "symbol": preview_row["symbol"],
                "side": "Sell" if position.get("side") == "Buy" else "Buy",
                "orderType": "Market", "qty": str(position.get("size")), "positionIdx": 0,
                "reduceOnly": True, "closeOnTrigger": True,
                "orderLinkId": "af-cls-" + uuid.uuid4().hex[:20]})
            check = await request("GET", "/v5/position/list", key, secret,
                                  {"category": "linear", "symbol": preview_row["symbol"]})
            position = next((p for p in check.get("list", [])
                             if dec(p.get("size", "0"), "position size") > 0), None)
            emergency_close_confirmed = position is None
        state_label = "filled_and_protection_verified" if position and protection_verified else (
            "acknowledged_waiting_for_fill" if not position and not emergency_close_confirmed else
            "closed_after_protection_failure" if emergency_close_confirmed else
            "urgent_testnet_position_review_required")
        result_record = {"acknowledged": True, "position_found": bool(position),
                         "protection_verified": protection_verified,
                         "emergency_close_confirmed": emergency_close_confirmed, "status": state_label}
        with db() as conn:
            conn.execute("UPDATE bybit_testnet_previews SET state='accepted',order_id=?,result=? WHERE id=? AND state='submitting'",
                         (exchange_order_id, json.dumps(result_record), order.preview_id))
        return {"submitted": True, "exchange": "Bybit V5 Testnet", "order_id": exchange_order_id,
                "order_link_id": order_link_id, "status": state_label,
                "position": position, "protection_verified": protection_verified,
                "emergency_close_confirmed": emergency_close_confirmed,
                "stop_loss": preview_row["stop_loss"], "take_profit": preview_row["take_profit"],
                "message": ("Bybit testnet confirms the filled position and both broker-side exits." if protection_verified else
                            "Protection was not verified. A reduce-only emergency close was submitted and position read-back is shown. Check Bybit testnet order history; do not retry this preview.")}
    except HTTPException as exc:
        with db() as conn:
            conn.execute("UPDATE bybit_testnet_previews SET state='unknown',result=? WHERE id=? AND state='submitting'",
                         (json.dumps({"error": str(exc.detail)}), order.preview_id))
        raise

