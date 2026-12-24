"""Explicitly confirmed Binance/Bybit SPOT testnet execution.

This module is pinned to official testnet hosts, reads only the existing
non-live encrypted credential names, and never enables margin or derivatives.
Orders are LIMIT IOC with a 0.5% price guard, typed confirmation, $25/order
and $100 combined daily notional caps. Autonomous Binance Testnet execution is available only through a separate opt-in worker, disabled by default.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
import threading
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .main import db, stamp
from .database import is_postgres
from .omonux_integrations import read_secret

router = APIRouter(prefix="/api/v1/trading/spot-testnet", tags=["OMONUX Spot Testnet"])
BINANCE_HOST = "https://testnet.binance.vision"
BYBIT_HOST = "https://api-testnet.bybit.com"
RECV_WINDOW = "5000"
MAX_ORDER = Decimal("25")
MAX_DAILY = Decimal("100")
PRICE_GUARD = Decimal("0.005")
TTL = 60
# Per-operation limits, in seconds. The signed account request gets a longer
# read window than the tiny public time request.
TIME_TIMEOUT = httpx.Timeout(connect=5.0, read=5.0, write=5.0, pool=2.0)
PRIVATE_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=2.0)
PUBLIC_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=2.0)
# Applies to idempotent GETs only. Order submission is always sent at most once.
READ_ATTEMPTS = 2
# Total wall-clock limits, including retries. Operator and Nginx give up at 120s,
# so the diagnostic's exchange calls must end well before that.
SIGNED_READ_DEADLINE = 40.0
MARKET_RULES_DEADLINE = 25.0
logger = logging.getLogger(__name__)


class _RedactSignature(logging.Filter):
    """httpx logs full request URLs at INFO, including signed query strings."""

    def filter(self, record):
        message = record.getMessage()
        if "signature=" in message:
            record.msg = re.sub(r"signature=[^&\s\"']+", "signature=[REDACTED]", message)
            record.args = ()
        return True


logging.getLogger("httpx").addFilter(_RedactSignature())
# PostgreSQL creates a composite row type alongside each table. Concurrent
# CREATE TABLE IF NOT EXISTS statements can still race on that type, so all
# Spot Testnet DDL is serialized with a transaction-scoped advisory lock.
_TABLE_DDL_LOCK = threading.Lock()
_SPOT_TESTNET_DDL_LOCK_ID = 731904221


def ensure_tables():
    with _TABLE_DDL_LOCK:
        with db() as conn:
            if is_postgres():
                conn.execute("SELECT pg_advisory_xact_lock(?)", (_SPOT_TESTNET_DDL_LOCK_ID,))
            conn.execute("""CREATE TABLE IF NOT EXISTS spot_testnet_orders (
            id TEXT PRIMARY KEY, exchange_name TEXT NOT NULL, symbol TEXT NOT NULL,
            side TEXT NOT NULL, quantity TEXT NOT NULL, reference_price TEXT NOT NULL,
            limit_price TEXT NOT NULL, notional_usdt TEXT NOT NULL,
            client_order_id TEXT NOT NULL UNIQUE, exchange_order_id TEXT,
            state TEXT NOT NULL, created_at TEXT NOT NULL, expires_at INTEGER NOT NULL,
            confirmation TEXT NOT NULL, response TEXT
        )""")


def dec(value, label):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(400, f"Invalid {label}.")
    if not result.is_finite():
        raise HTTPException(400, f"Invalid {label}.")
    return result


def _credentials(exchange: str):
    prefix = "binance" if exchange == "binance" else "bybit"
    key, secret = read_secret(f"{prefix}_api_key"), read_secret(f"{prefix}_api_secret")
    if not key or not secret:
        raise HTTPException(409, f"Save {exchange.title()} TESTNET credentials first. Never use LIVE credentials here.")
    return key, secret


def _binance_sign(secret: str, params: dict) -> dict:
    values = dict(params)
    values["signature"] = hmac.new(secret.encode(), urlencode(values).encode(), hashlib.sha256).hexdigest()
    return values


class BinanceRequestError(HTTPException):
    """A safe Binance failure that records which stage failed and why."""

    def __init__(self, status_code: int, message: str, stage: str, category: str):
        super().__init__(status_code, f"{message} [stage={stage}, category={category}]")
        self.stage = stage
        self.category = category


def _transport_category(exc: httpx.RequestError) -> str:
    for kind, category in (
        (httpx.ConnectTimeout, "connect_timeout"),
        (httpx.ReadTimeout, "read_timeout"),
        (httpx.WriteTimeout, "write_timeout"),
        (httpx.PoolTimeout, "pool_timeout"),
        (httpx.TimeoutException, "timeout"),
        (httpx.ConnectError, "connect_error"),
    ):
        if isinstance(exc, kind):
            return category
    return "network_error"


def _rejection_category(status, code) -> str:
    if status in (418, 429):
        return "rate_limited"
    if code == -1021:
        return "clock_skew"
    if status in (401, 403) or code in (-1022, -2014, -2015):
        return "auth_rejected"
    if status == 451:
        return "restricted_location"
    if status is not None and status >= 500:
        return "exchange_unavailable"
    return "http_rejection"


def _binance_failure(exc: Exception, stage: str, key: str, secret: str) -> BinanceRequestError:
    """Convert a failure without echoing URLs, signatures, credentials or headers."""
    status = exchange_code = None
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else None
        exchange_message = None
        try:
            payload = exc.response.json() if exc.response is not None else {}
            if isinstance(payload, dict):
                exchange_code = payload.get("code") if isinstance(payload.get("code"), int) else None
                exchange_message = payload.get("msg")
        except (ValueError, TypeError):
            pass
        safe_message = str(exchange_message or "Exchange rejected the request.")
        for credential in (key, secret):
            if credential:
                safe_message = safe_message.replace(credential, "[REDACTED]")
        safe_message = re.sub(r"(?i)(api[_ -]?key|secret|signature|token|authorization)\s*[:=]\s*[^\s,;]+", r"\1=[REDACTED]", safe_message)
        category = _rejection_category(status, exchange_code)
        status_code = 502
        message = f"Binance Spot Testnet HTTP rejection (status={status}, code={exchange_code}): {safe_message[:180]}"
    elif isinstance(exc, httpx.TimeoutException):
        category, status_code = _transport_category(exc), 504
        message = "Binance Spot Testnet request timed out."
    elif isinstance(exc, httpx.RequestError):
        category, status_code = _transport_category(exc), 503
        message = ("Could not connect to Binance Spot Testnet (DNS/TCP/TLS connection failure)."
                   if category == "connect_error"
                   else f"Binance Spot Testnet network request failed ({type(exc).__name__}).")
    else:
        category, status_code = "invalid_response", 502
        message = "Binance Spot Testnet returned invalid JSON or malformed data."

    # An order that may have reached the exchange must never be reported as unsent.
    never_sent = category in ("connect_timeout", "pool_timeout", "connect_error")
    # HTTP 408 and codes -1006/-1007 mean Binance does not know the outcome.
    rejected = (status is not None and status < 500 and status != 408
                and exchange_code not in (-1006, -1007))
    if stage == "order_submission" and not (never_sent or rejected):
        message += " Order outcome is UNKNOWN: check Testnet order history and do not retry."
    else:
        message += " No order was submitted."
    logger.warning("Binance Spot Testnet request failed: stage=%s category=%s status=%s code=%s",
                   stage, category, status, exchange_code)
    return BinanceRequestError(status_code, message, stage, category)


def _is_transient(exc: BinanceRequestError) -> bool:
    return exc.category in ("connect_timeout", "read_timeout", "write_timeout", "pool_timeout",
                            "timeout", "connect_error", "network_error")


async def _binance_server_time_offset_ms(client) -> int:
    """Estimate Binance's clock offset using the midpoint of a public time request."""
    started_ms = int(time.time() * 1000)
    response = await client.get(BINANCE_HOST + "/api/v3/time", timeout=TIME_TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    server_time = int(payload["serverTime"])
    finished_ms = int(time.time() * 1000)
    if server_time <= 0:
        raise ValueError("Binance returned an invalid server timestamp.")
    return server_time - ((started_ms + finished_ms) // 2)


async def _synchronize_clock(client, key: str, secret: str) -> int:
    for attempt in range(1, READ_ATTEMPTS + 1):
        try:
            return await _binance_server_time_offset_ms(client)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            failure = _binance_failure(exc, "server_time", key, secret)
            if attempt == READ_ATTEMPTS or not _is_transient(failure):
                raise failure from None


async def _within(coroutine, seconds: float, label: str):
    try:
        return await asyncio.wait_for(coroutine, seconds)
    except asyncio.TimeoutError:
        raise HTTPException(504, f"{label} exceeded its {seconds:g}s total deadline. No order was submitted.") from None


async def _binance(method: str, path: str, key: str, secret: str, params=None, private=True):
    # Binance Spot Test Network supports /api endpoints only. Keep /sapi
    # (including withdrawal/transfer APIs) impossible from this integration.
    if not path.startswith("/api/") or path.startswith("/sapi/"):
        raise HTTPException(403, "Only Binance Spot Test Network /api endpoints are permitted.")
    if method != "GET":
        stage = "order_submission"
    elif not private:
        stage = "public_market_data"
    else:
        stage = "account_request" if path == "/api/v3/account" else "signed_request"
    progress = {"stage": stage}
    send = _binance_send(method, path, key, secret, params, private, stage, progress)
    # Never cancel an order submission from outside: only signed reads are cut off.
    if method != "GET" or not private:
        return await send
    try:
        return await asyncio.wait_for(send, SIGNED_READ_DEADLINE)
    except asyncio.TimeoutError:
        current = progress["stage"]
        logger.warning("Binance Spot Testnet request failed: stage=%s category=deadline_exceeded", current)
        raise BinanceRequestError(
            504, f"Binance Spot Testnet request timed out after {SIGNED_READ_DEADLINE:g}s in total. No order was submitted.",
            current, "deadline_exceeded") from None


async def _binance_send(method, path, key, secret, params, private, stage, progress):
    attempts = READ_ATTEMPTS if method == "GET" and private else 1
    timeout = PRIVATE_TIMEOUT if private else PUBLIC_TIMEOUT

    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(1, attempts + 1):
            values = dict(params or {})
            if private:
                # Do not trust the container clock for signed exchange requests.
                # Synchronize and re-sign on every attempt so a retry never
                # reuses a stale timestamp.
                progress["stage"] = "server_time"
                offset_ms = await _synchronize_clock(client, key, secret)
                progress["stage"] = stage
                values.update({"recvWindow": RECV_WINDOW,
                               "timestamp": str(int(time.time() * 1000) + offset_ms)})
                values = _binance_sign(secret, values)
            try:
                response = await client.request(method, BINANCE_HOST + path, params=values,
                                                headers={"X-MBX-APIKEY": key}, timeout=timeout)
                response.raise_for_status()
                payload = response.json()
                if stage == "account_request" and not (isinstance(payload, dict) and "canTrade" in payload):
                    raise ValueError("Binance returned a malformed account response.")
                return payload
            except (httpx.HTTPError, ValueError) as exc:
                # "from None" keeps the signed request URL out of tracebacks.
                failure = _binance_failure(exc, stage, key, secret)
                if attempt == attempts or not _is_transient(failure):
                    raise failure from None


def _bybit_sign(secret: str, timestamp: str, key: str, payload: str) -> str:
    raw = timestamp + key + RECV_WINDOW + payload
    return hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()


async def _bybit(method: str, path: str, key: str, secret: str, params=None, body=None, private=True):
    params, body = params or {}, body or {}
    timestamp = str(int(time.time() * 1000))
    query = urlencode(sorted((str(k), str(v)) for k, v in params.items()))
    body_text = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    headers = {"Content-Type": "application/json"}
    if private:
        payload = query if method == "GET" else body_text
        headers.update({
            "X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": RECV_WINDOW,
            "X-BAPI-SIGN": _bybit_sign(secret, timestamp, key, payload),
            "X-BAPI-SIGN-TYPE": "2",
        })
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            if method == "GET":
                response = await client.get(BYBIT_HOST + path, params=params, headers=headers)
            else:
                response = await client.post(BYBIT_HOST + path, content=body_text, headers=headers)
        response.raise_for_status()
        data = response.json()
        if data.get("retCode") != 0:
            raise HTTPException(502, "Bybit Spot Testnet rejected the request. Check testnet permissions, balance and symbol rules.")
        return data.get("result", {})
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Bybit Spot Testnet could not confirm the request. Check testnet order history before retrying.")


async def _account(exchange: str, key: str, secret: str):
    if exchange == "binance":
        account = await _binance("GET", "/api/v3/account", key, secret)
        # Spot Test Network API keys do not expose a withdrawal permission
        # toggle. Binance documents that testnet assets cannot be transferred
        # in or out and that only /api (not /sapi) endpoints are supported.
        # Therefore enforce Spot trading permission here and enforce the
        # withdrawal boundary by pinning every request to /api endpoints.
        if account.get("canTrade") is not True:
            raise HTTPException(403, "Binance Spot Testnet account does not permit Spot trading.")
        return account
    info = await _bybit("GET", "/v5/user/query-api", key, secret)
    permissions = info.get("permissions") or {}
    if info.get("readOnly") or "SpotTrade" not in permissions.get("Spot", []):
        raise HTTPException(403, "Bybit testnet key must have SpotTrade permission and be read/write.")
    if "Withdraw" in permissions.get("Wallet", []):
        raise HTTPException(403, "Remove withdrawal permission from the Bybit testnet API key.")
    return await _bybit("GET", "/v5/account/wallet-balance", key, secret, {"accountType": "UNIFIED"})


async def _market_rules(exchange: str, symbol: str, key: str, secret: str):
    if exchange == "binance":
        info, ticker = await _binance("GET", "/api/v3/exchangeInfo", key, secret, {"symbol": symbol}, private=False), await _binance("GET", "/api/v3/ticker/bookTicker", key, secret, {"symbol": symbol}, private=False)
        item = next((x for x in info.get("symbols", []) if x.get("symbol") == symbol), None)
        if not item or item.get("status") != "TRADING" or not item.get("isSpotTradingAllowed"):
            raise HTTPException(400, "Symbol is not enabled for Binance Spot Testnet trading.")
        filters = {x["filterType"]: x for x in item.get("filters", [])}
        lot = filters.get("LOT_SIZE", {})
        tick = dec(filters.get("PRICE_FILTER", {}).get("tickSize", "0"), "price tick")
        step = dec(lot.get("stepSize", "0"), "quantity step")
        if tick <= 0 or step <= 0:
            raise HTTPException(502, "Binance returned invalid trading filters.")
        bid, ask = dec(ticker.get("bidPrice"), "best bid"), dec(ticker.get("askPrice"), "best ask")
        return {"price": (bid + ask) / 2, "bid": bid, "ask": ask, "tick": tick, "step": step,
                "min_qty": dec(lot.get("minQty", "0"), "minimum quantity"),
                "max_qty": dec(lot.get("maxQty", "0"), "maximum quantity"),
                "min_notional": dec((filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}).get("minNotional", "0"), "minimum notional")}
    info = await _bybit("GET", "/v5/market/instruments-info", key, secret, {"category": "spot", "symbol": symbol}, private=False)
    ticker = await _bybit("GET", "/v5/market/orderbook", key, secret, {"category": "spot", "symbol": symbol, "limit": 1}, private=False)
    item = next((x for x in info.get("list", []) if x.get("symbol") == symbol), None)
    if not item or item.get("status") != "Trading":
        raise HTTPException(400, "Symbol is not enabled for Bybit Spot Testnet trading.")
    lot = item.get("lotSizeFilter", {})
    price_filter = item.get("priceFilter", {})
    tick = dec(price_filter.get("tickSize", "0"), "price tick")
    step = dec(lot.get("basePrecision", lot.get("qtyStep", "0")), "quantity step")
    if tick <= 0 or step <= 0:
        raise HTTPException(502, "Bybit returned invalid Spot trading filters.")
    bids, asks = ticker.get("b", []), ticker.get("a", [])
    if not bids or not asks:
        raise HTTPException(502, "Bybit Spot order book is empty.")
    bid, ask = dec(bids[0][0], "best bid"), dec(asks[0][0], "best ask")
    return {"price": (bid + ask) / 2, "bid": bid, "ask": ask, "tick": tick, "step": step,
            "min_qty": dec(lot.get("minOrderQty", "0"), "minimum quantity"),
            "max_qty": dec(lot.get("maxOrderQty", "0"), "maximum quantity"),
            "min_notional": dec(lot.get("minOrderAmt", "0"), "minimum notional")}


def _free_balance(exchange: str, account: dict, asset: str) -> Decimal:
    if exchange != "binance":
        raise HTTPException(500, "Bybit Spot availability must be checked with the exchange's Spot borrow-check endpoint.")
    row = next((x for x in account.get("balances", []) if x.get("asset") == asset), {})
    return dec(row.get("free", "0"), f"{asset} free balance")


async def _bybit_spot_available(key: str, secret: str, symbol: str, side: str) -> Decimal:
    # Bybit explicitly distinguishes actual Spot balance from borrowable margin
    # quantity. Use spotMaxTradeAmount/spotMaxTradeQty, never the deprecated
    # availableToWithdraw field or margin-inclusive maxTrade* fields.
    result = await _bybit("GET", "/v5/order/spot-borrow-check", key, secret,
                          {"category": "spot", "symbol": symbol,
                           "side": "Buy" if side == "BUY" else "Sell"})
    field = "spotMaxTradeAmount" if side == "BUY" else "spotMaxTradeQty"
    if result.get(field) in (None, ""):
        raise HTTPException(409, f"Bybit did not return actual non-borrowed Spot availability ({field}).")
    return dec(result[field], f"Bybit Spot available {'quote' if side == 'BUY' else 'base'} amount")


class Preview(BaseModel):
    exchange: str = Field(pattern="^(binance|bybit)$")
    symbol: str = Field(min_length=5, max_length=20, pattern="^[A-Za-z0-9]+$")
    side: str = Field(pattern="^(BUY|SELL|buy|sell)$")
    quantity: Decimal = Field(gt=0, max_digits=24, decimal_places=12)


class Confirm(BaseModel):
    preview_id: str = Field(min_length=36, max_length=36)
    confirmation: str = Field(min_length=15, max_length=80)



def _assert_emergency_stop_clear():
    """Fail closed when the shared trading safety state is missing or stopped."""
    try:
        with db() as conn:
            safety = conn.execute(
                "SELECT emergency_stopped,reason FROM trading_safety_state WHERE id=1"
            ).fetchone()
    except Exception as exc:
        raise HTTPException(503, "Trading safety state is unavailable. Spot Testnet order submission is blocked.") from exc
    if not safety:
        raise HTTPException(503, "Trading safety state is missing. Spot Testnet order submission is blocked.")
    if bool(safety["emergency_stopped"]):
        reason = safety["reason"] or "Emergency stop is active."
        raise HTTPException(423, f"{reason} Spot Testnet order submission is blocked.")


def _day_start():
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


async def operator_diagnostic(exchange: str = "binance", symbol: str = "BTCUSDT") -> dict:
    """Read-only per-check Testnet readiness report; never creates an order."""
    ensure_tables()
    exchange = exchange.lower()
    symbol = symbol.upper()
    if exchange not in ("binance", "bybit"):
        raise HTTPException(400, "Choose Binance or Bybit Spot Testnet.")

    checks = {}
    account = None
    rules = None
    balances = {}
    key = secret = None

    try:
        key, secret = _credentials(exchange)
        checks["credentials_present"] = {"status": "PASS", "evidence": "Encrypted TESTNET credential pair is present."}
    except HTTPException as exc:
        checks["credentials_present"] = {"status": "FAIL", "evidence": str(exc.detail)}
        for name in ("authentication", "spot_trading_permission", "account_balances"):
            checks[name] = {"status": "NOT VERIFIED", "evidence": "Blocked because TESTNET credentials are unavailable."}
        if exchange == "binance":
            checks["withdrawal_restriction"] = {
                "status": "PASS",
                "evidence": "Binance Spot Test Network integration is pinned to /api endpoints and rejects /sapi transfer/withdrawal paths."
            }
        key = secret = None
    else:
        if exchange == "binance":
            try:
                account = await _binance("GET", "/api/v3/account", key, secret)
                checks["server_time_sync"] = {"status": "PASS", "evidence": "Binance server time was retrieved and used to sign the account request."}
                checks["authentication"] = {"status": "PASS", "evidence": "Signed account request accepted by testnet.binance.vision."}
            except HTTPException as exc:
                failure = {"status": "FAIL", "evidence": str(exc.detail)}
                if isinstance(exc, BinanceRequestError):
                    failure.update({"stage": exc.stage, "error_category": exc.category})
                if failure.get("stage") == "server_time":
                    checks["server_time_sync"] = failure
                    checks["authentication"] = {"status": "NOT VERIFIED", "evidence": "The signed account request was not completed because server-time synchronization failed."}
                else:
                    if failure.get("stage"):
                        checks["server_time_sync"] = {"status": "PASS", "evidence": "Binance server time was retrieved before the account request."}
                    checks["authentication"] = failure
            if account is not None:
                can_trade = account.get("canTrade") is True
                checks["spot_trading_permission"] = {
                    "status": "PASS" if can_trade else "FAIL",
                    "evidence": f"Binance account canTrade={str(account.get('canTrade')).lower()}."
                }
                checks["withdrawal_restriction"] = {
                    "status": "PASS",
                    "evidence": "Spot Test Network integration is pinned to /api endpoints; /sapi transfer and withdrawal paths are rejected locally."
                }
                balances = {
                    "USDT": {"free": "0", "locked": "0"},
                    "BTC": {"free": "0", "locked": "0"},
                }
                for item in account.get("balances", []):
                    if item.get("asset") in ("USDT", "BTC"):
                        balances[item["asset"]] = {"free": str(item.get("free", "0")), "locked": str(item.get("locked", "0"))}
                checks["account_balances"] = {
                    "status": "PASS",
                    "evidence": "USDT and BTC balance fields were returned by the authenticated account endpoint.",
                    "balances": balances
                }
            else:
                for name in ("spot_trading_permission", "account_balances"):
                    checks[name] = {"status": "NOT VERIFIED", "evidence": "Account authentication did not complete."}
                checks["withdrawal_restriction"] = {
                    "status": "PASS",
                    "evidence": "Binance Spot Test Network integration is pinned to /api endpoints and rejects /sapi transfer/withdrawal paths."
                }
        else:
            try:
                account = await _within(_account(exchange, key, secret), SIGNED_READ_DEADLINE, "Bybit account check")
                checks["authentication"] = {"status": "PASS", "evidence": "Signed Bybit V5 testnet account request accepted."}
                api_info = await _within(_bybit("GET", "/v5/user/query-api", key, secret), 15.0, "Bybit permission check")
                permissions = api_info.get("permissions") or {}
                spot_ok = not api_info.get("readOnly") and "SpotTrade" in permissions.get("Spot", [])
                withdrawals_ok = "Withdraw" not in permissions.get("Wallet", [])
                checks["spot_trading_permission"] = {"status": "PASS" if spot_ok else "FAIL", "evidence": "Bybit API permissions checked for SpotTrade and read/write access."}
                checks["withdrawal_restriction"] = {"status": "PASS" if withdrawals_ok else "FAIL", "evidence": "Bybit API permissions checked for absence of Wallet Withdraw."}
                checks["account_balances"] = {"status": "PASS", "evidence": "Authenticated Unified wallet-balance request returned."}
            except HTTPException as exc:
                checks.setdefault("authentication", {"status": "FAIL", "evidence": str(exc.detail)})
                for name in ("spot_trading_permission", "withdrawal_restriction", "account_balances"):
                    checks.setdefault(name, {"status": "NOT VERIFIED", "evidence": "Account permission or balance request did not complete."})

    if key is None or secret is None:
        checks["market_rules"] = {"status": "NOT VERIFIED", "evidence": "Market-data check was not attempted because Testnet credentials are missing."}
    else:
        try:
            rules = await _within(_market_rules(exchange, symbol, key, secret), MARKET_RULES_DEADLINE, "Market rules check")
            checks["market_rules"] = {
                "status": "PASS",
                "evidence": "Symbol status, Spot eligibility, tick size, quantity step, min/max quantity and minimum notional were retrieved.",
                "bid": str(rules["bid"]), "ask": str(rules["ask"]),
                "tick_size": str(rules["tick"]), "quantity_step": str(rules["step"]),
                "min_quantity": str(rules["min_qty"]), "max_quantity": str(rules["max_qty"]),
                "minimum_notional": str(rules["min_notional"])
            }
        except HTTPException as exc:
            checks["market_rules"] = {"status": "FAIL", "evidence": str(exc.detail)}
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            checks["market_rules"] = {"status": "FAIL", "evidence": f"Market data response was malformed ({type(exc).__name__})."}

    try:
        with db() as conn:
            safety = conn.execute("SELECT emergency_stopped,reason,updated FROM trading_safety_state WHERE id=1").fetchone()
        if not safety:
            raise RuntimeError("Safety state row is missing.")
        stopped = bool(safety["emergency_stopped"])
        checks["emergency_stop"] = {
            "status": "PASS",
            "evidence": "Emergency stop is ACTIVE; order execution is blocked." if stopped else "Emergency stop is inactive and available for guarded Testnet execution."
        }
    except Exception:
        safety, stopped = None, True
        checks["emergency_stop"] = {"status": "FAIL", "evidence": "Safety state unavailable; execution fails closed."}

    balances = checks.get("account_balances", {}).get("balances", balances)
    if exchange == "binance":
        if account is None or rules is None:
            checks["tradeable_balance"] = {"status": "NOT VERIFIED", "evidence": "Tradeable balance requires authenticated balances and valid BTCUSDT market rules."}
        else:
            usdt_free = dec(balances.get("USDT", {}).get("free", "0"), "USDT free balance")
            btc_free = dec(balances.get("BTC", {}).get("free", "0"), "BTC free balance")
            has_buy_balance = usdt_free >= rules["min_notional"]
            has_sell_balance = btc_free * rules["price"] >= rules["min_notional"]
            checks["tradeable_balance"] = {
                "status": "PASS" if has_buy_balance or has_sell_balance else "FAIL",
                "evidence": "At least one side has enough non-locked Testnet funds for the exchange minimum order."
                if has_buy_balance or has_sell_balance
                else "USDT and BTC free balances are both below the exchange minimum order notional."
            }
    required_checks = ["credentials_present", "authentication", "spot_trading_permission", "withdrawal_restriction", "market_rules"]
    if exchange == "binance":
        required_checks.append("tradeable_balance")
    all_exchange_checks = all(checks.get(name, {}).get("status") == "PASS" for name in required_checks)
    ready = all_exchange_checks and not stopped
    return {
        "exchange": exchange, "environment": "TESTNET", "symbol": symbol,
        "checks": checks,
        "authenticated": checks.get("authentication", {}).get("status") == "PASS",
        "spot_trading_permitted": checks.get("spot_trading_permission", {}).get("status") == "PASS",
        "withdrawals_disabled": checks.get("withdrawal_restriction", {}).get("status") == "PASS",
        "withdrawal_safety": (
            "NOT_APPLICABLE_TESTNET_NO_TRANSFER_OR_WITHDRAWAL_ENDPOINTS"
            if exchange == "binance" and checks.get("withdrawal_restriction", {}).get("status") == "PASS"
            else "WITHDRAW_PERMISSION_ABSENT"
            if exchange == "bybit" and checks.get("withdrawal_restriction", {}).get("status") == "PASS"
            else "NOT_VERIFIED"
        ),
        "balances": balances,
        "market_data": ({"bid": str(rules["bid"]), "ask": str(rules["ask"]), "mid": str(rules["price"])} if rules else {}),
        "emergency_stop": {"active": stopped, "reason": safety["reason"] if safety else "Safety state unavailable"},
        "diagnostic_complete": all(item.get("status") != "NOT VERIFIED" for item in checks.values()),
        "ready_for_testnet_execution": ready,
        "order_submission_allowed": ready,
        "order_submitted": False,
        "note": "Read-only Testnet diagnostic. Binance Spot Test Network supports no asset transfers or withdrawals; this integration rejects /sapi paths. No order was created or submitted."
    }

@router.get("/status")
def status():
    ensure_tables()
    with db() as conn:
        rows = conn.execute("SELECT exchange_name,state,COUNT(*) AS count FROM spot_testnet_orders GROUP BY exchange_name,state").fetchall()
        recent = conn.execute("SELECT id,exchange_name,symbol,side,quantity,limit_price,notional_usdt,state,created_at,exchange_order_id FROM spot_testnet_orders ORDER BY created_at DESC LIMIT 20").fetchall()
    try:
        from .omonux_spot_testnet_auto import auto_status
        autonomous = auto_status()
    except Exception:
        autonomous = {"enabled": False, "mode": "TESTNET_ONLY", "emergency_stop_active": True}
    return {"mode": "SPOT_TESTNET_ONLY", "automatic_orders": bool(autonomous.get("enabled")), "live_credentials_used": False,
            "autonomous_mode": autonomous,
            "limits_usdt": {"per_order": str(MAX_ORDER), "combined_daily": str(MAX_DAILY)},
            "exchanges": ["Binance Spot Testnet", "Bybit Spot Testnet"],
            "counts": [dict(x) for x in rows], "recent_orders": [dict(x) for x in recent]}


@router.post("/preview")
async def preview(request: Preview):
    ensure_tables()
    _assert_emergency_stop_clear()
    exchange, symbol, side = request.exchange.lower(), request.symbol.upper(), request.side.upper()
    if not symbol.endswith("USDT"):
        raise HTTPException(400, "Only USDT-quoted Spot pairs are supported.")
    key, secret = _credentials(exchange)
    account = await _account(exchange, key, secret)
    rules = await _market_rules(exchange, symbol, key, secret)
    qty = request.quantity
    if qty % rules["step"] != 0 or qty < rules["min_qty"] or (rules["max_qty"] > 0 and qty > rules["max_qty"]):
        raise HTTPException(400, "Quantity does not satisfy the exchange Spot lot-size rules.")
    # IOC limit prices are capped at 0.5% through the opposite side of book.
    raw_limit = rules["ask"] * (Decimal("1") + PRICE_GUARD) if side == "BUY" else rules["bid"] * (Decimal("1") - PRICE_GUARD)
    rounding = ROUND_UP if side == "BUY" else ROUND_DOWN
    limit_price = (raw_limit / rules["tick"]).to_integral_value(rounding=rounding) * rules["tick"]
    notional = qty * limit_price
    if notional > MAX_ORDER:
        raise HTTPException(400, f"Order notional exceeds the {MAX_ORDER} USDT per-order cap.")
    if notional < rules["min_notional"]:
        raise HTTPException(400, f"Order is below the exchange minimum notional of {rules['min_notional']} USDT.")
    base, quote = symbol[:-4], "USDT"
    needed_asset, needed = (quote, notional) if side == "BUY" else (base, qty)
    available = (_free_balance(exchange, account, needed_asset) if exchange == "binance"
                 else await _bybit_spot_available(key, secret, symbol, side))
    if available < needed:
        raise HTTPException(400, f"Insufficient available non-borrowed {needed_asset} testnet balance.")
    preview_id, client_id = str(uuid.uuid4()), "omx-" + uuid.uuid4().hex[:24]
    expires = int(time.time()) + TTL
    confirmation = f"CONFIRM {exchange.upper()} TESTNET {side} {symbol}"
    with db() as conn:
        used = conn.execute("SELECT COALESCE(SUM(CAST(notional_usdt AS REAL)),0) FROM spot_testnet_orders WHERE state IN ('submitting','submitted','unknown') AND created_at >= ?", (_day_start(),)).fetchone()[0]
        if dec(used, "daily usage") + notional > MAX_DAILY:
            raise HTTPException(409, "Combined Binance and Bybit Spot Testnet daily cap would be exceeded.")
        conn.execute("""INSERT INTO spot_testnet_orders(id,exchange_name,symbol,side,quantity,reference_price,limit_price,notional_usdt,client_order_id,state,created_at,expires_at,confirmation)
                        VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?)""",
                     (preview_id, exchange, symbol, side, str(qty), str(rules["price"]), str(limit_price), str(notional), client_id, stamp(), expires, confirmation))
    return {"preview_id": preview_id, "exchange": exchange.title() + " Spot Testnet", "symbol": symbol,
            "side": side, "quantity": str(qty), "reference_price": str(rules["price"]),
            "limit_price": str(limit_price), "time_in_force": "IOC", "max_notional_usdt": str(notional),
            "price_guard_percent": "0.5", "expires_at": expires, "confirmation_text": confirmation,
            "warning": "TESTNET ONLY. LIMIT IOC may partially fill or expire unfilled. Spot order endpoints do not attach a guaranteed stop-loss. No live funds are used."}


@router.post("/confirm")
async def confirm(request: Confirm):
    ensure_tables()
    _assert_emergency_stop_clear()
    with db() as conn:
        row = conn.execute("SELECT * FROM spot_testnet_orders WHERE id=?", (request.preview_id,)).fetchone()
    if not row or row["state"] != "pending":
        raise HTTPException(404, "Pending Spot Testnet preview not found or already used.")
    if int(time.time()) > int(row["expires_at"]):
        with db() as conn:
            conn.execute("UPDATE spot_testnet_orders SET state='expired' WHERE id=? AND state='pending'", (request.preview_id,))
        raise HTTPException(410, "Preview expired. Create a new preview.")
    if request.confirmation != row["confirmation"]:
        raise HTTPException(400, f'Type exactly "{row["confirmation"]}" to confirm.')
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        used = conn.execute("SELECT COALESCE(SUM(CAST(notional_usdt AS REAL)),0) FROM spot_testnet_orders WHERE state IN ('submitting','submitted','unknown') AND created_at >= ?", (_day_start(),)).fetchone()[0]
        if dec(used, "daily usage") + dec(row["notional_usdt"], "order notional") > MAX_DAILY:
            raise HTTPException(409, "Combined daily Spot Testnet cap has been reached.")
        claimed = conn.execute("UPDATE spot_testnet_orders SET state='submitting' WHERE id=? AND state='pending'", (request.preview_id,)).rowcount
        if claimed != 1:
            raise HTTPException(409, "This preview is already being processed.")
    exchange = row["exchange_name"]
    try:
        key, secret = _credentials(exchange)
        account = await _account(exchange, key, secret)
        base, quote = row["symbol"][:-4], "USDT"
        needed_asset = quote if row["side"] == "BUY" else base
        needed = dec(row["notional_usdt"], "order notional") if row["side"] == "BUY" else dec(row["quantity"], "quantity")
        available = (_free_balance(exchange, account, needed_asset) if exchange == "binance"
                     else await _bybit_spot_available(key, secret, row["symbol"], row["side"]))
        if available < needed:
            raise HTTPException(400, f"Insufficient available non-borrowed {needed_asset} testnet balance at confirmation.")
        # Refresh the order book and reject if price moved more than the guard.
        rules = await _market_rules(exchange, row["symbol"], key, secret)
        reference = dec(row["reference_price"], "preview reference")
        if abs(rules["price"] - reference) / reference > PRICE_GUARD:
            raise HTTPException(409, "Spot price moved more than 0.5% since preview. Do not reuse this preview.")
        # Recheck immediately before the only exchange order-submission call.
        _assert_emergency_stop_clear()
        if exchange == "binance":
            payload = {"symbol": row["symbol"], "side": row["side"], "type": "LIMIT",
                       "timeInForce": "IOC", "quantity": row["quantity"], "price": row["limit_price"],
                       "newClientOrderId": row["client_order_id"], "newOrderRespType": "FULL"}
            result = await _binance("POST", "/api/v3/order", key, secret, payload)
            order_id, state = str(result.get("orderId", "")), str(result.get("status", "UNKNOWN")).lower()
        else:
            payload = {"category": "spot", "symbol": row["symbol"],
                       "side": "Buy" if row["side"] == "BUY" else "Sell",
                       "orderType": "Limit", "qty": row["quantity"], "price": row["limit_price"],
                       "timeInForce": "IOC", "isLeverage": 0, "orderLinkId": row["client_order_id"]}
            result = await _bybit("POST", "/v5/order/create", key, secret, body=payload)
            order_id, state = str(result.get("orderId", "")), "acknowledged"
        if not order_id:
            raise HTTPException(502, "Exchange returned no order ID. Check testnet order history; never retry this preview.")
        with db() as conn:
            conn.execute("UPDATE spot_testnet_orders SET state='submitted',exchange_order_id=?,response=? WHERE id=? AND state='submitting'",
                         (order_id, json.dumps(result), request.preview_id))
        return {"submitted": True, "exchange": exchange.title() + " Spot Testnet",
                "exchange_order_id": order_id, "client_order_id": row["client_order_id"],
                "exchange_status": state, "response": result,
                "notice": "Testnet order acknowledged. Verify final fills in the exchange order history; do not retry this preview."}
    except HTTPException as exc:
        with db() as conn:
            conn.execute("UPDATE spot_testnet_orders SET state='unknown',response=? WHERE id=? AND state='submitting'",
                         (json.dumps({"error": str(exc.detail)}), request.preview_id))
        raise


@router.get("/orders/{preview_id}/reconcile")
async def reconcile_order(preview_id: str):
    """Read the exchange's order record; never resubmit or alter an order."""
    ensure_tables()
    with db() as conn:
        row = conn.execute("SELECT * FROM spot_testnet_orders WHERE id=?", (preview_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Spot Testnet order record not found.")
    exchange = row["exchange_name"]
    key, secret = _credentials(exchange)
    if exchange == "binance":
        result = await _binance("GET", "/api/v3/order", key, secret,
                                {"symbol": row["symbol"], "origClientOrderId": row["client_order_id"]})
    else:
        result = await _bybit("GET", "/v5/order/realtime", key, secret,
                              {"category": "spot", "symbol": row["symbol"],
                               "orderLinkId": row["client_order_id"]})
        items = result.get("list", [])
        if not items:
            result = await _bybit("GET", "/v5/order/history", key, secret,
                                  {"category": "spot", "symbol": row["symbol"],
                                   "orderLinkId": row["client_order_id"]})
            items = result.get("list", [])
        result = items[0] if items else {"found": False, "orderLinkId": row["client_order_id"]}
    with db() as conn:
        conn.execute("UPDATE spot_testnet_orders SET response=? WHERE id=?",
                     (json.dumps(result), preview_id))
    return {"exchange": exchange.title() + " Spot Testnet", "preview_id": preview_id,
            "client_order_id": row["client_order_id"], "exchange_order": result,
            "found": bool(result and result.get("found") is not False),
            "read_only_reconciliation": True}


@router.get("/orders")
def orders(limit: int = 50):
    if limit < 1 or limit > 200:
        raise HTTPException(400, "Limit must be between 1 and 200.")
    ensure_tables()
    with db() as conn:
        rows = conn.execute("SELECT id,exchange_name,symbol,side,quantity,reference_price,limit_price,notional_usdt,client_order_id,exchange_order_id,state,created_at FROM spot_testnet_orders ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]
