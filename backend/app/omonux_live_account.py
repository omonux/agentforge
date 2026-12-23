"""Read-only production account connectivity for OMONUX.

These endpoints query real exchange accounts but never submit, cancel, or amend orders.
Use API keys with read-only permissions and withdrawals disabled.
"""
import base64
import hashlib
import hmac
from datetime import datetime, timezone
from decimal import Decimal
from pydantic import BaseModel, Field
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException
from starlette.concurrency import run_in_threadpool

from .omonux_integrations import read_secret

router = APIRouter(prefix="/api/v1/trading/live-account", tags=["OMONUX Live Account"])
RECV_WINDOW = "5000"


def binance_live_signature(secret: str, params: dict) -> str:
    return hmac.new(secret.encode(), urlencode(params).encode(), hashlib.sha256).hexdigest()


def bybit_live_signature(secret: str, timestamp: str, api_key: str, query: str) -> str:
    payload = timestamp + api_key + RECV_WINDOW + query
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


@router.post("/binance")
async def binance_live_account():
    api_key = read_secret("binance_live_api_key")
    api_secret = read_secret("binance_live_api_secret")
    if not api_key or not api_secret:
        raise HTTPException(409, "Save separate Binance LIVE account credentials first.")
    params = {"recvWindow": RECV_WINDOW, "timestamp": str(int(time.time() * 1000))}
    params["signature"] = binance_live_signature(api_secret, params)
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(
                "https://api.binance.com/api/v3/account",
                params=params,
                headers={"X-MBX-APIKEY": api_key},
            )
        response.raise_for_status()
        data = response.json()
        balances = [
            {"asset": item["asset"], "free": item["free"], "locked": item["locked"]}
            for item in data.get("balances", [])
            if float(item.get("free", 0) or 0) > 0 or float(item.get("locked", 0) or 0) > 0
        ]
        return {
            "connected": True, "environment": "LIVE", "exchange": "Binance Spot",
            "account_type": "spot", "can_trade": bool(data.get("canTrade")),
            "can_withdraw": bool(data.get("canWithdraw")), "balances": balances,
            "notice": "Real account data retrieved. This endpoint is read-only and did not place an order.",
        }
    except httpx.HTTPStatusError:
        raise HTTPException(502, "Binance rejected the live account check. Verify the LIVE key, secret, IP allowlist and read permission.")
    except (httpx.RequestError, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Could not complete the Binance live account check.")


@router.post("/bybit")
async def bybit_live_account():
    api_key = read_secret("bybit_live_api_key")
    api_secret = read_secret("bybit_live_api_secret")
    if not api_key or not api_secret:
        raise HTTPException(409, "Save separate Bybit LIVE account credentials first.")
    timestamp = str(int(time.time() * 1000))
    query = "accountType=UNIFIED"
    signature = bybit_live_signature(api_secret, timestamp, api_key, query)
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(
                "https://api.bybit.com/v5/account/wallet-balance",
                params={"accountType": "UNIFIED"},
                headers={
                    "X-BAPI-API-KEY": api_key, "X-BAPI-SIGN": signature,
                    "X-BAPI-SIGN-TYPE": "2", "X-BAPI-TIMESTAMP": timestamp,
                    "X-BAPI-RECV-WINDOW": RECV_WINDOW,
                },
            )
        response.raise_for_status()
        data = response.json()
        if data.get("retCode") != 0:
            raise HTTPException(502, "Bybit rejected the live account check. Verify the LIVE key, secret, IP allowlist and read permission.")
        coins = []
        for account in data.get("result", {}).get("list", []):
            for coin in account.get("coin", []):
                if float(coin.get("walletBalance", 0) or 0) > 0:
                    coins.append({
                        "coin": coin.get("coin"),
                        "wallet_balance": coin.get("walletBalance"),
                        "available_balance": coin.get("availableToWithdraw"),
                    })
        return {
            "connected": True, "environment": "LIVE", "exchange": "Bybit V5",
            "account_type": "UNIFIED", "balances": coins,
            "notice": "Real account data retrieved. This endpoint is read-only and did not place an order.",
        }
    except HTTPException:
        raise
    except httpx.HTTPStatusError:
        raise HTTPException(502, "Bybit rejected the live account check. Verify the LIVE key, secret, IP allowlist and read permission.")
    except (httpx.RequestError, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Could not complete the Bybit live account check.")

@router.post("/okx")
async def okx_live_account():
    """Read-only OKX balance check; this endpoint never submits or changes orders."""
    api_key = read_secret("okx_live_api_key")
    api_secret = read_secret("okx_live_api_secret")
    passphrase = read_secret("okx_live_api_passphrase")
    if not api_key or not api_secret or not passphrase:
        raise HTTPException(409, "Save the OKX LIVE read-only key, secret and passphrase first.")
    timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    request_path = "/api/v5/account/balance"
    prehash = timestamp + "GET" + request_path
    signature = base64.b64encode(
        hmac.new(api_secret.encode(), prehash.encode(), hashlib.sha256).digest()
    ).decode()
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(
                "https://www.okx.com" + request_path,
                headers={
                    "OK-ACCESS-KEY": api_key,
                    "OK-ACCESS-SIGN": signature,
                    "OK-ACCESS-TIMESTAMP": timestamp,
                    "OK-ACCESS-PASSPHRASE": passphrase,
                },
            )
        response.raise_for_status()
        data = response.json()
        if data.get("code") != "0":
            raise HTTPException(502, "OKX rejected the read-only account check. Verify the key, passphrase, regional API domain and Read permission.")
        account = (data.get("data") or [{}])[0]
        balances = [
            {
                "currency": item.get("ccy"),
                "equity": item.get("eq"),
                "available_balance": item.get("availBal"),
            }
            for item in account.get("details", [])
            if float(item.get("eq", 0) or 0) > 0
        ]
        return {
            "connected": True,
            "environment": "LIVE",
            "exchange": "OKX",
            "account_type": "Unified",
            "total_equity": account.get("totalEq"),
            "balances": balances,
            "notice": "Real account data retrieved. This endpoint is read-only and did not place or change an order.",
        }
    except HTTPException:
        raise
    except httpx.HTTPStatusError:
        raise HTTPException(502, "OKX rejected the read-only account check. Verify the key, passphrase, regional API domain and Read permission.")
    except (httpx.RequestError, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Could not complete the OKX live account check.")



@router.post("/alpaca")
async def alpaca_live_account():
    return await _alpaca_account("live", "https://api.alpaca.markets")


@router.post("/alpaca-paper")
async def alpaca_paper_account():
    return await _alpaca_account("paper", "https://paper-api.alpaca.markets")


async def _alpaca_account(mode: str, base_url: str):
    api_key = await run_in_threadpool(read_secret, f"alpaca_{mode}_api_key")
    api_secret = await run_in_threadpool(read_secret, f"alpaca_{mode}_api_secret")
    if not api_key or not api_secret:
        raise HTTPException(409, f"Save the Alpaca {mode} key ID and secret first.")
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.get(
                base_url + "/v2/account",
                headers={"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": api_secret},
            )
        response.raise_for_status()
        account = response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise HTTPException(502, f"Alpaca rejected the credentials. Check that these are {mode} Trading API keys.") from exc
        raise HTTPException(502, f"Alpaca account check returned HTTP {status}.") from exc
    except (httpx.RequestError, ValueError) as exc:
        raise HTTPException(502, "Could not complete the Alpaca account check.") from exc
    if not isinstance(account, dict) or not isinstance(account.get("status"), str):
        raise HTTPException(502, "Alpaca returned an unexpected account response.")
    blocked = account.get("account_blocked") is not False or account.get("trading_blocked") is not False
    status = account["status"]
    notice = f"Alpaca {mode} account verified. Status: {status}."
    if blocked:
        notice += " Broker trading is blocked or unverified."
    return {"connected": True, "environment": mode.upper(), "exchange": "Alpaca",
            "cash": account.get("cash"), "equity": account.get("equity"),
            "account_status": status, "trading_blocked": blocked, "notice": notice}


MAX_PAPER_PLANNED_RISK_USD = Decimal("5.00")


def _validate_paper_risk(quantity: int, entry: Decimal, stop: Decimal) -> Decimal:
    planned_risk = (entry - stop) * quantity
    if planned_risk > MAX_PAPER_PLANNED_RISK_USD:
        raise HTTPException(422, "Planned loss at the stop exceeds the $5 paper-order risk limit. Reduce quantity or move the stop closer.")
    return planned_risk


class AlpacaPaperBracket(BaseModel):
    symbol: str = Field(pattern=r"^[A-Z][A-Z.]{0,9}$")
    quantity: int = Field(ge=1, le=100)
    entry_limit: Decimal = Field(gt=0, max_digits=9, decimal_places=2)
    stop_loss: Decimal = Field(gt=0, max_digits=9, decimal_places=2)
    take_profit: Decimal = Field(gt=0, max_digits=9, decimal_places=2)
    client_order_id: str = Field(pattern=r"^af-(?:paper|auto)-[a-f0-9]{32}$")


@router.post("/alpaca/paper/bracket")
async def alpaca_paper_bracket(order: AlpacaPaperBracket):
    """Submit a long-only equity bracket using Alpaca paper credentials."""
    # Enforce the shared emergency stop for manual and automated paper entries.
    from .main import trading_safety_status
    if trading_safety_status().get("emergency_stopped"):
        raise HTTPException(423, "Trading emergency stop is active. No Alpaca Paper order was submitted.")
    if not order.stop_loss < order.entry_limit < order.take_profit:
        raise HTTPException(422, "Set stop loss below the entry limit and take profit above it.")
    _validate_paper_risk(order.quantity, order.entry_limit, order.stop_loss)
    api_key = await run_in_threadpool(read_secret, "alpaca_paper_api_key")
    api_secret = await run_in_threadpool(read_secret, "alpaca_paper_api_secret")
    if not api_key or not api_secret:
        raise HTTPException(409, "Save the Alpaca paper key ID and secret first.")
    body = {
        "symbol": order.symbol, "qty": str(order.quantity), "side": "buy",
        "type": "limit", "limit_price": str(order.entry_limit),
        "time_in_force": "gtc", "order_class": "bracket",
        "stop_loss": {"stop_price": str(order.stop_loss)},
        "take_profit": {"limit_price": str(order.take_profit)},
        "client_order_id": order.client_order_id,
    }
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            # Validate the ticker with Alpaca before submitting. This turns
            # common typos (for example, SYP instead of SPY) into a clear
            # field error instead of an opaque broker 422.
            asset_response = await client.get(
                f"https://paper-api.alpaca.markets/v2/assets/{order.symbol}",
                headers={"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": api_secret},
            )
            if asset_response.status_code == 404:
                raise HTTPException(422, f"Alpaca does not recognize the stock symbol {order.symbol}. Check the ticker (for example, SPY).")
            asset_response.raise_for_status()
            asset = asset_response.json()
            if asset.get("class") != "us_equity" or asset.get("status") != "active" or asset.get("tradable") is not True:
                raise HTTPException(422, f"{order.symbol} is not an active, tradable U.S. stock in this Alpaca Paper account.")
            response = await client.post(
                "https://paper-api.alpaca.markets/v2/orders",
                headers={"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": api_secret},
                json=body,
            )
        response.raise_for_status()
        accepted = response.json()
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (400, 422):
            try:
                detail = exc.response.json().get("message")
            except (ValueError, TypeError, AttributeError):
                detail = None
            reason = str(detail).strip()[:240] if detail else "The ticker, price levels, account permissions, or order parameters were rejected."
            raise HTTPException(422, f"Alpaca rejected this Paper order: {reason} Check the order history before retrying.") from exc
        raise HTTPException(502, f"Alpaca Paper returned HTTP {status}. Check Paper order history before retrying.") from exc
    except (httpx.RequestError, ValueError) as exc:
        raise HTTPException(502, "Paper order outcome is unknown. Check Alpaca using the client order ID before retrying.") from exc
    if not isinstance(accepted, dict) or not accepted.get("id"):
        raise HTTPException(502, "Paper order outcome is unknown. Check Alpaca before retrying.")
    return {"environment": "PAPER", "id": accepted["id"],
            "status": accepted.get("status"), "client_order_id": order.client_order_id}

@router.get("/alpaca-paper/spy-price")
async def alpaca_paper_spy_price():
    key = await run_in_threadpool(read_secret, "alpaca_paper_api_key")
    secret = await run_in_threadpool(read_secret, "alpaca_paper_api_secret")
    if not key or not secret:
        raise HTTPException(409, "Connect Alpaca Paper first.")
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            response = await client.get(
                "https://data.alpaca.markets/v2/stocks/SPY/trades/latest",
                params={"feed": "iex"},
                headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
            )
        response.raise_for_status()
        trade = response.json()["trade"]
        price = Decimal(str(trade["p"]))
        timestamp = trade["t"]
        if not price.is_finite() or price <= 0 or not isinstance(timestamp, str):
            raise ValueError("Invalid trade")
    except (httpx.HTTPError, ValueError, ArithmeticError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Alpaca IEX price unavailable.") from exc
    return {"price": str(price), "timestamp": timestamp}
