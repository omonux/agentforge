"""AgentForge Forex V1: read-only MT5/MetaApi quote adapter and conservative paper plans.

No broker order placement, no credential persistence, no leverage, no guaranteed profits.
The MetaApi URL is explicitly configured by the operator, not user-supplied.
"""
from __future__ import annotations
import math
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlparse
import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/trading/forex", tags=["Forex paper research"])
PAIRS = {"EURUSD": 0.0001, "GBPUSD": 0.0001, "USDJPY": 0.01}
MAX_SPREAD_PIPS = 2.0
MAX_QUOTE_AGE_SECONDS = 30
VIRTUAL_BALANCE_USD = 100.0


class Quote(BaseModel):
    symbol: str
    bid: float = Field(gt=0, allow_inf_nan=False)
    ask: float = Field(gt=0, allow_inf_nan=False)
    timestamp: datetime


def validate_quote(quote: Quote, now: datetime | None = None) -> dict:
    symbol = quote.symbol.upper().replace("/", "")
    if symbol not in PAIRS:
        raise ValueError("Unsupported Forex pair")
    if quote.ask <= quote.bid:
        raise ValueError("Invalid bid/ask quote")
    clock = now or datetime.now(timezone.utc)
    ts = quote.timestamp
    if ts.tzinfo is None:
        raise ValueError("Quote must have a timezone-aware timestamp")
    age = (clock - ts.astimezone(timezone.utc)).total_seconds()
    if age < -5 or age > MAX_QUOTE_AGE_SECONDS:
        raise ValueError("Forex quote is stale or has an invalid future timestamp")
    spread = (quote.ask - quote.bid) / PAIRS[symbol]
    if not math.isfinite(spread) or spread > MAX_SPREAD_PIPS:
        raise ValueError("Forex spread exceeds safety limit")
    return {"symbol": symbol, "bid": quote.bid, "ask": quote.ask,
            "spread_pips": round(spread, 3), "quote_age_seconds": round(age, 2),
            "timestamp": ts.isoformat(), "source": "configured MetaApi MT5 read-only feed"}


def paper_plan(quote: Quote, *, side: str, stop_pips: float,
               confidence: float, risk_percent: float = 0.5) -> dict:
    market = validate_quote(quote)
    if side not in ("BUY", "SELL"):
        raise ValueError("A verified directional signal is required")
    if not (0.1 <= risk_percent <= 1.0 and 0 <= confidence <= 100):
        raise ValueError("Risk or confidence out of range")
    if confidence < 85:
        raise ValueError("Forex entry blocked: confidence below 85")
    if not (5 <= stop_pips <= 100):
        raise ValueError("Stop must be between 5 and 100 pips")
    # Only a read-only plan; units are base currency, no broker lot rounding.
    # Approximate quote-currency P&L is converted to USD for JPY pairs.
    pip = PAIRS[market["symbol"]]
    entry = quote.ask if side == "BUY" else quote.bid
    stop = entry + (-1 if side == "BUY" else 1) * stop_pips * pip
    target = entry + (1 if side == "BUY" else -1) * stop_pips * pip * 2
    conversion = 1 / entry if market["symbol"].endswith("JPY") else 1
    # Include spread and modeled slippage in the risk budget.
    total_risk_pips = stop_pips + market["spread_pips"] + 0.5
    units = (VIRTUAL_BALANCE_USD * risk_percent / 100) / (total_risk_pips * pip * conversion)
    # No leverage: at most $10 of notional from a $100 virtual account.
    units = min(units, 10 / entry)
    return {"mode": "paper_preview_only", "execution": "no_order_placed",
            "symbol": market["symbol"], "side": side, "entry": round(entry, 6),
            "stop": round(stop, 6), "target": round(target, 6),
            "units": round(units, 8), "maximum_notional_usd": 10,
            "risk_percent": risk_percent, "spread_pips": market["spread_pips"],
            "slippage_assumption_pips": 0.5,
            "virtual_starting_balance_usd": VIRTUAL_BALANCE_USD,
            "notice": "No trade was opened. Stops cannot guarantee exit prices; Forex profits are not guaranteed."}


# TickerAll credentials are configured only through Render environment secrets.
# No key is accepted from the browser or returned by any API route.
import re

TICKERALL_BASE = "https://api.tickerall.com"
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _feed_configured() -> bool:
    return bool(os.getenv("TICKERALL_API_KEY"))


def _tickerall_http_error(exc: BaseException, operation: str) -> str:
    """Return useful upstream diagnostics without exposing URLs, keys, or bodies."""
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        code = response.status_code
        if code in (401, 403):
            return f"TickerAll rejected the API key or its {operation} permission (HTTP {code}). Check the key and account access in TickerAll."
        if code == 409:
            return "TickerAll reports the MT5 session is not ready (HTTP 409). Reconnect the demo account in TickerAll and retry."
        if code == 429:
            retry = response.headers.get("Retry-After")
            suffix = f" Retry after {retry} seconds." if retry and retry.isdigit() else " Wait for the provider cooldown before retrying."
            return "TickerAll rate limit is active (HTTP 429)." + suffix
        if code >= 500:
            return f"TickerAll is temporarily unavailable for {operation} (HTTP {code}). Retry after the provider recovers."
        return f"TickerAll rejected the {operation} request (HTTP {code}); check the request and account setup."
    if isinstance(exc, httpx.TimeoutException):
        return f"TickerAll timed out while {operation}. The request may be delayed; retry after a short pause."
    return f"Could not reach TickerAll while {operation}. Check the service connection and retry."


async def _tickerall_get(path: str, params: dict | None = None):
    token = os.getenv("TICKERALL_API_KEY", "")
    if not token:
        raise ValueError("TickerAll API key not configured in Render")
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        response = await client.get(TICKERALL_BASE + path,
                                    params=params,
                                    headers={"Authorization": "Bearer " + token})
        if response.status_code in (401, 403):
            raise ValueError(f"TickerAll rejected the API key or read permission (HTTP {response.status_code})")
        if response.status_code == 409:
            raise ValueError("TickerAll reports the MT5 session is not ready (HTTP 409); reconnect the demo account and retry")
        if response.status_code == 429:
            retry = response.headers.get("Retry-After")
            suffix = f" Retry after {retry} seconds." if retry and retry.isdigit() else " Wait for the provider cooldown before retrying."
            raise ValueError("TickerAll rate limit is active (HTTP 429)." + suffix)
        response.raise_for_status()
        return response.json()


def _account_id() -> str:
    account_id = os.getenv("TICKERALL_ACCOUNT_ID", "")
    if not _ACCOUNT_RE.fullmatch(account_id):
        raise ValueError("Set TICKERALL_ACCOUNT_ID in Render using the account ID returned by TickerAll")
    return account_id

 
def resolve_broker_forex_symbol(catalog: list[str], market: str) -> str:
    """Resolve a supported major pair to one exact broker-native symbol.

    Never guess a broker symbol or silently select among ambiguous suffixes.
    Exact names win; a small allowlist handles common broker suffixes.
    """
    market = market.upper()
    if market not in PAIRS:
        raise ValueError("Unsupported Forex pair")
    if not isinstance(catalog, list) or any(not isinstance(x, str) for x in catalog):
        raise ValueError("TickerAll broker symbol catalogue is unavailable or malformed")
    exact = [x for x in catalog if x.upper() == market]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ValueError(f"TickerAll returned duplicate exact symbols for {market}")
    suffixes = ("PRO", "RAW", "ECN", "M", "A", "C")
    matches = []
    for name in catalog:
        token = re.sub(r"[^A-Z0-9]", "", name.upper())
        for suffix in suffixes:
            if token.endswith(suffix) and token[:-len(suffix)] == market:
                matches.append(name)
                break
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"Multiple broker symbols match {market}; check the TickerAll symbol catalogue")
    raise ValueError(f"TickerAll account does not list {market} or a supported broker suffix. Check its symbol catalogue.")


@router.get("/status")
def forex_status():
    return {"module": "AgentForge Forex Intelligence V1",
            "provider": "TickerAll", "broker": "MetaTrader 5",
            "markets": sorted(PAIRS), "feed_configured": _feed_configured(),
            "account_configured": bool(_ACCOUNT_RE.fullmatch(os.getenv("TICKERALL_ACCOUNT_ID", ""))),
            "execution_enabled": False, "mode": "paper_research_only",
            "virtual_starting_balance_usd": VIRTUAL_BALANCE_USD,
            "max_paper_notional_usd": 10,
            "next_step": "Set TICKERALL_API_KEY in Render; use Check connection to find the account ID, then set TICKERALL_ACCOUNT_ID. No broker orders are enabled."}


@router.get("/accounts")
async def forex_accounts():
    try:
        payload = await _tickerall_get("/v1/accounts")
        if not isinstance(payload, list):
            raise ValueError("TickerAll returned unexpected account list")
        # Only safe metadata, never passwords, tokens, balances or full account numbers.
        return {"accounts": [{"id": str(a.get("id", "")),
                              "broker": a.get("broker"),
                              "server": a.get("server"),
                              "is_demo": a.get("isDemo"),
                              "status": a.get("status"),
                              "hot": a.get("hot")}
                             for a in payload if isinstance(a, dict)]}
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except httpx.HTTPError as exc:
        raise HTTPException(503, _tickerall_http_error(exc, "reading the account list")) from exc


@router.get("/account")
async def forex_account(account_id: str | None = None):
    try:
        # Allow verification of an ID discovered from the read-only accounts list.
        # Never accept arbitrary paths or use this for broker order execution.
        if account_id is not None:
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", account_id):
                raise ValueError("Invalid TickerAll account ID")
            listed = await _tickerall_get("/v1/accounts")
            if not isinstance(listed, list) or not any(isinstance(a, dict) and str(a.get("id")) == account_id for a in listed):
                raise ValueError("Account ID not present in connected TickerAll accounts")
            selected_id = account_id
        else:
            selected_id = _account_id()
        payload = await _tickerall_get("/v1/accounts/" + selected_id)
        if not isinstance(payload, dict) or payload.get("isDemo") is not True:
            raise ValueError("Only verified MT5 demo accounts are supported")
        return {"status": payload.get("status"), "is_demo": True,
                "broker": payload.get("broker"), "server": payload.get("server"),
                "account": {"currency": (payload.get("account") or {}).get("currency"),
                            "balance": (payload.get("account") or {}).get("balance"),
                            "equity": (payload.get("account") or {}).get("equity")},
                "execution_enabled": False}
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except httpx.HTTPError as exc:
        raise HTTPException(503, _tickerall_http_error(exc, "reading the MT5 account")) from exc


def _safe_position_number(value):
    """Return finite broker numeric values, including numeric strings."""
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _first_present(position, *keys):
    """Choose the first present non-null field, preserving zero as meaningful."""
    for key in keys:
        if key in position and position[key] is not None:
            return position[key]
    return None


def _broker_price(position, *keys):
    value = _first_present(position, *keys)
    return _safe_position_number(value)


def _stop_status(position, keys):
    """Unknown is not the same as absent. A zero broker stop means unset."""
    raw = _first_present(position, *keys)
    if raw is None:
        return "unknown"
    number = _safe_position_number(raw)
    if number is None or number < 0:
        return "unknown"
    return "set" if number > 0 else "not_set"


def _normalize_demo_positions(payload):
    """Allowlist broker fields; never claim stop protection without evidence."""
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict) and isinstance(payload.get("positions"), list):
        rows = payload["positions"]
    else:
        raise ValueError("TickerAll positions response has an unexpected shape")
    if len(rows) > 1000 or any(not isinstance(p, dict) for p in rows):
        raise ValueError("TickerAll positions response invalid")
    positions = []
    sl_keys = ("stopLoss", "stop_loss", "sl", "stopLossPrice", "stop_loss_price")
    tp_keys = ("takeProfit", "take_profit", "tp", "takeProfitPrice", "take_profit_price")
    for p in rows:
        side = _first_present(p, "side", "type", "direction")
        if isinstance(side, (int, float)) and not isinstance(side, bool):
            side = {0: "BUY", 1: "SELL"}.get(side, "UNKNOWN")
        positions.append({
            "ticket": str(_first_present(p, "ticket", "positionId", "position_id", "id"))[:80] if _first_present(p, "ticket", "positionId", "position_id", "id") is not None else None,
            "symbol": str(p["symbol"])[:80] if p.get("symbol") is not None else None,
            "side": str(side or "UNKNOWN")[:32],
            "volume": _broker_price(p, "volume", "lots", "lot"),
            "open_price": _broker_price(p, "openPrice", "priceOpen", "price_open", "open_price", "entryPrice", "entry_price", "price"),
            "stop_loss": _broker_price(p, *sl_keys),
            "take_profit": _broker_price(p, *tp_keys),
            "stop_loss_status": _stop_status(p, sl_keys),
            "take_profit_status": _stop_status(p, tp_keys),
            "profit": _broker_price(p, "profit", "floatingProfit", "floating_profit"),
            "magic": int(p["magic"]) if type(p.get("magic")) is int else None,
        })
    return positions


@router.get("/positions")
async def forex_open_positions():
    """Read-only positions for the configured account, verified as demo in both views."""
    try:
        account_id = _account_id()
        roster = await _tickerall_get("/v1/accounts")
        if not isinstance(roster, list) or not any(
            isinstance(row, dict) and row.get("id") == account_id
            and row.get("isDemo") is True and str(row.get("broker", "")).lower() == "mt5"
            for row in roster
        ):
            raise ValueError("Configured account is not a verified MT5 demo account in roster")
        account = await _tickerall_get("/v1/accounts/" + account_id)
        if not isinstance(account, dict) or account.get("isDemo") is not True or str(account.get("broker", "")).lower() != "mt5":
            raise ValueError("Configured account is not a verified MT5 demo account")
        raw = await _tickerall_get("/v1/accounts/" + account_id + "/positions")
        positions = _normalize_demo_positions(raw)
        return {"positions": positions, "count": len(positions),
                "account_id": account_id, "execution_enabled": False,
                "source": "TickerAll MT5 demo read-only positions",
                "stop_verification": "broker_snapshot_only_not_execution_authorization",
                "stop_status_counts": {status: sum(p["stop_loss_status"] == status for p in positions)
                                       for status in ("set", "not_set", "unknown")}}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (httpx.HTTPError, TypeError, AttributeError) as exc:
        if isinstance(exc, httpx.HTTPError):
            detail = _tickerall_http_error(exc, "reading MT5 positions")
        else:
            detail = "TickerAll returned an invalid MT5 positions response; no order is permitted."
        raise HTTPException(503, detail) from exc


class DemoStopUpdate(BaseModel):
    ticket: str = Field(pattern=r"^[0-9]{1,20}$")
    stop_loss: float = Field(gt=0, allow_inf_nan=False)
    confirmation: bool = False


class DemoAutoProtectRequest(BaseModel):
    ticket: str = Field(pattern=r"^[0-9]{1,20}$")
    confirmation: bool = False


@router.post("/positions/protect")
async def protect_existing_demo_position(request: DemoStopUpdate):
    """Explicit one-ticket MT5 demo SL change, with broker read-back confirmation."""
    import uuid
    from .tickerall_demo_transport import _request, BrokerUnavailable
    if os.getenv("TICKERALL_DEMO_STOP_UPDATES_ENABLED") != "true":
        raise HTTPException(403, "Demo stop updates are disabled. Set TICKERALL_DEMO_STOP_UPDATES_ENABLED=true only after reviewing the risk.")
    if request.confirmation is not True:
        raise HTTPException(422, "Explicit confirmation required")
    try:
        account_id = _account_id()
        roster = await _tickerall_get("/v1/accounts")
        account = await _tickerall_get("/v1/accounts/" + account_id)
        if not isinstance(roster, list) or not any(isinstance(a,dict) and a.get("id")==account_id and a.get("isDemo") is True and str(a.get("broker","")).lower()=="mt5" for a in roster):
            raise ValueError("Account not verified MT5 demo in roster")
        if not isinstance(account,dict) or account.get("isDemo") is not True or str(account.get("broker","")).lower()!="mt5":
            raise ValueError("Account not verified MT5 demo")
        raw = await _tickerall_get("/v1/accounts/" + account_id + "/positions")
        positions = _normalize_demo_positions(raw)
        position = next((p for p in positions if p["ticket"]==request.ticket),None)
        if position is None:
            raise ValueError("Position ticket no longer open; refresh positions")
        if position["stop_loss_status"]=="set":
            raise ValueError("Position already has a stop; refresh before modifying")
        side = position["side"].upper()
        symbol = position["symbol"]
        if side not in ("BUY","SELL") or not symbol or not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}",symbol):
            raise ValueError("Broker position direction or symbol invalid")
        quote = await _tickerall_get("/v1/accounts/" + account_id + "/symbols/" + symbol + "/quote")
        spec_response = await _tickerall_get("/v1/accounts/" + account_id + "/symbols/" + symbol + "/spec")
        from .forex_demo_preflight import validate_protective_stop
        spec = spec_response.get("spec") if isinstance(spec_response,dict) else None
        validation = validate_protective_stop(spec,quote,side=side,stop_loss=request.stop_loss)
        # The user supplies the price; never infer a stop from a fictional quote.
        key = str(uuid.uuid4())
        await _request("PATCH", "/v1/accounts/" + account_id + "/positions/" + request.ticket,
                       payload={"stopLoss":request.stop_loss},idempotency_key=key)
        confirmed_raw = await _tickerall_get("/v1/accounts/" + account_id + "/positions")
        confirmed = next((p for p in _normalize_demo_positions(confirmed_raw) if p["ticket"]==request.ticket),None)
        if not confirmed or confirmed["stop_loss_status"]!="set" or abs(confirmed["stop_loss"]-request.stop_loss)>1e-7:
            raise HTTPException(409,"Broker update submitted but stop not confirmed by read-back. Check MT5 before retrying; do not blindly resend.")
        return {"ticket":request.ticket,"stop_loss":confirmed["stop_loss"],"confirmed":True,
                "source":"TickerAll broker position read-back","execution":"demo_stop_modified",
                "broker_stop_level_points":validation["broker_stop_level_points"]}
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    except BrokerUnavailable as exc:
        raise HTTPException(503,"Broker modification unavailable or uncertain. Inspect MT5 before retrying.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(503,_tickerall_http_error(exc, "updating the demo position")) from exc


@router.post("/positions/auto-protect")
async def auto_protect_existing_demo_position(request: DemoAutoProtectRequest):
    """Calculate and install a <=$4-risk SL/TP pair on one MT5 DEMO position.

    Owner-authenticated and explicitly confirmed in the UI. Prices and sizing
    come from the broker position and contract specification; clients cannot
    supply or override them. This may reduce or realize an existing position.
    """
    import uuid
    from decimal import Decimal
    from .tickerall_demo_transport import _request, get_demo_account, BrokerUnavailable
    from .forex_demo_risk import build_existing_position_protection, RiskRejected
    if request.confirmation is not True:
        raise HTTPException(422, "Confirm protection for this one MT5 DEMO position")
    try:
        account_id = _account_id()
        roster = await _tickerall_get("/v1/accounts")
        account = await get_demo_account(account_id)
        row = next((a for a in roster if isinstance(a, dict) and a.get("id") == account_id), None) if isinstance(roster, list) else None
        if not (row and row.get("isDemo") is True
                and str(row.get("broker", "")).lower() == "mt5"
                and row.get("hot") is True
                and str(row.get("status", "")).lower() in ("online", "connected")
                and str(account.get("broker", "")).lower() == "mt5"
                and str(account.get("status", "")).lower() == "online"):
            raise ValueError("A hot, online MT5 DEMO account must be verified")
        positions_raw = await _tickerall_get("/v1/accounts/" + account_id + "/positions")
        position = next((p for p in _normalize_demo_positions(positions_raw)
                         if p["ticket"] == request.ticket), None)
        if position is None:
            raise ValueError("That demo position is no longer open; refresh positions")
        if position["stop_loss_status"] != "not_set" or position["take_profit_status"] != "not_set":
            raise ValueError("This action only protects a position with both SL and TP unset; refresh and review existing protection")
        side = position["side"].upper()
        symbol = position["symbol"]
        if side not in ("BUY", "SELL") or not symbol or not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", symbol):
            raise ValueError("Broker position direction or symbol is invalid")
        details = account.get("account")
        if not isinstance(details, dict):
            raise ValueError("Broker account equity and currency are unavailable")
        quote = await _tickerall_get(f"/v1/accounts/{account_id}/symbols/{symbol}/quote")
        spec_response = await _tickerall_get(f"/v1/accounts/{account_id}/symbols/{symbol}/spec")
        spec = spec_response.get("spec") if isinstance(spec_response, dict) else None
        market = quote.get("quote", quote) if isinstance(quote, dict) else None
        if not isinstance(spec, dict) or spec.get("specSource") != "broker" or spec.get("name", spec.get("symbol")) != symbol:
            raise ValueError("Broker-sourced contract specifications unavailable")
        if not isinstance(market, dict) or market.get("symbol") != symbol:
            raise ValueError("Current broker quote is unavailable")
        plan = build_existing_position_protection(
            side=side, reference_price=market.get("bid") if side == "BUY" else market.get("ask"),
            volume=position["volume"],
            tick_size=spec.get("tickSize"), tick_value_account_per_lot=spec.get("tickValueAccount"),
            account_equity=details.get("equity"), account_currency=details.get("currency"),
            bid=market.get("bid"), ask=market.get("ask"),
            point=spec.get("point"), stop_level_points=spec.get("stopLevel"),
        )
        key = str(uuid.uuid4())
        await _request("PATCH", f"/v1/accounts/{account_id}/positions/{request.ticket}",
                       payload={"stopLoss": float(plan["stop_loss"]),
                                "takeProfit": float(plan["take_profit"])},
                       idempotency_key=key)
        readback_raw = await _tickerall_get("/v1/accounts/" + account_id + "/positions")
        readback = next((p for p in _normalize_demo_positions(readback_raw)
                         if p["ticket"] == request.ticket), None)
        tolerance = Decimal(str(spec["tickSize"])) / 2
        if not (readback and readback["stop_loss_status"] == "set"
                and readback["take_profit_status"] == "set"
                and abs(Decimal(str(readback["stop_loss"])) - Decimal(plan["stop_loss"])) <= tolerance
                and abs(Decimal(str(readback["take_profit"])) - Decimal(plan["take_profit"])) <= tolerance):
            raise HTTPException(409, "Protection request sent but both levels were not confirmed by broker read-back. Inspect MT5; do not blindly retry.")
        return {"mode": "DEMO_ONLY", "ticket": request.ticket,
                "stop_loss": readback["stop_loss"], "take_profit": readback["take_profit"],
                "risk_amount_usd": plan["risk_amount_usd"], "risk_cap_usd": plan["risk_cap_usd"],
                "reward_to_risk": plan["reward_to_risk"], "confirmed": True,
                "source": "TickerAll broker position read-back", "order_submitted": False}
    except RiskRejected as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except BrokerUnavailable as exc:
        raise HTTPException(503, "Broker protection update unavailable or uncertain. Inspect MT5 before retrying.") from exc
    except (httpx.HTTPError, TypeError, AttributeError, KeyError) as exc:
        raise HTTPException(503, "Broker protection update could not be verified. Inspect MT5 before retrying.") from exc


@router.get("/auto-trade/risk-evidence")
async def mt5_demo_risk_evidence():
    """Read-only broker-vs-Neon equity evidence. No order, no baseline mutation.

    A first observed equity snapshot during the day is NOT a true
    start-of-day baseline; never silently initialize one here.
    """
    from decimal import Decimal, InvalidOperation
    from .tickerall_demo_transport import get_demo_account, _request, BrokerUnavailable
    from .forex_neon_journal import NeonDemoJournal, DurableJournalUnavailable
    account_id = _account_id()
    evidence = {"mode": "DEMO_ONLY", "read_only": True, "order_submitted": False,
                "account_verified": False, "equity_verified": False,
                "broker_equity": None, "currency": None, "baseline": None,
                "daily_drawdown_percent": None, "daily_limit_reached": None,
                "unresolved_orders": None, "emergency_stop_active": True,
                "execution_authorized": False, "blockers": []}
    try:
        account = await get_demo_account(account_id)
        roster = await _request("GET", "/v1/accounts")
        if not isinstance(roster, list):
            raise BrokerUnavailable("Account roster unavailable")
        row = next((r for r in roster if isinstance(r, dict) and r.get("id") == account_id), None)
        if not (row and row.get("isDemo") is True
                and str(row.get("broker", "")).lower() == "mt5"
                and str(account.get("broker", "")).lower() == "mt5"
                and row.get("hot") is True
                and str(row.get("status", "")).lower() in ("online", "connected")
                and str(account.get("status", "")).lower() == "online"):
            raise BrokerUnavailable("MT5 demo session unverified")
        evidence["account_verified"] = True
        details = account.get("account")
        if not isinstance(details, dict):
            raise BrokerUnavailable("Broker equity details unavailable")
        equity = Decimal(str(details.get("equity")))
        currency = details.get("currency")
        if not equity.is_finite() or equity <= 0 or not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
            raise BrokerUnavailable("Broker equity or currency invalid")
        evidence["broker_equity"] = str(equity)
        evidence["currency"] = currency.upper()
        evidence["equity_verified"] = True
        journal = NeonDemoJournal()
        snapshot = journal.safety_snapshot(account_id)
        evidence["emergency_stop_active"] = snapshot["emergency_stop_active"]
        evidence["unresolved_orders"] = snapshot["unresolved_order_count"]
        baseline = journal.daily_equity_baseline(account_id, datetime.now(timezone.utc).date())
        evidence["baseline"] = baseline
        if baseline is None:
            evidence["blockers"].append("No broker-verified start-of-day equity baseline stored")
        elif baseline["currency"] != currency.upper():
            evidence["blockers"].append("Broker currency differs from daily baseline")
        else:
            start = Decimal(baseline["start_equity"])
            drawdown = (start - equity) / start * 100
            evidence["daily_drawdown_percent"] = str(drawdown)
            evidence["daily_limit_reached"] = drawdown >= Decimal("1")
        if evidence["emergency_stop_active"]:
            evidence["blockers"].append("Emergency stop engaged")
        if evidence["unresolved_orders"]:
            evidence["blockers"].append("Unresolved demo orders require reconciliation")
        if evidence["daily_limit_reached"] is True:
            evidence["blockers"].append("Daily loss limit reached")
    except (BrokerUnavailable, DurableJournalUnavailable, InvalidOperation,
            ValueError, TypeError, httpx.HTTPError):
        evidence["blockers"].append("Broker or Neon risk evidence unavailable")
    evidence["blockers"].append("Protected-order acceptance and execution reconciliation not yet verified")
    return evidence


@router.get("/auto-trade/reconciliation-audit")
async def mt5_demo_reconciliation_audit():
    """Read-only journal-to-broker audit. NEVER marks an uncertain order resolved.

    Position count alone cannot prove whether a broker accepted an order.
    """
    from .tickerall_demo_transport import get_demo_account, _request, BrokerUnavailable
    from .forex_neon_journal import NeonDemoJournal, DurableJournalUnavailable
    account_id = _account_id()
    result = {"mode": "DEMO_ONLY", "read_only": True, "order_submitted": False,
              "journal_available": False, "broker_verified": False,
              "unresolved_orders": [], "broker_position_count": None,
              "reconciled": False, "execution_authorized": False, "blockers": []}
    try:
        journal = NeonDemoJournal()
        result["unresolved_orders"] = journal.unresolved_orders(account_id)
        result["journal_available"] = True
    except (DurableJournalUnavailable, ValueError):
        result["blockers"].append("Neon order journal unavailable")
    try:
        account = await get_demo_account(account_id)
        roster = await _request("GET", "/v1/accounts")
        row = next((x for x in roster if isinstance(x, dict) and x.get("id") == account_id), None) if isinstance(roster, list) else None
        if not (row and row.get("isDemo") is True
                and str(row.get("broker", "")).lower() == "mt5"
                and str(account.get("broker", "")).lower() == "mt5"):
            raise BrokerUnavailable("Demo broker identity unverified")
        positions = await _request("GET", f"/v1/accounts/{account_id}/positions")
        rows = positions if isinstance(positions, list) else positions.get("positions")
        if not isinstance(rows, list):
            raise BrokerUnavailable("Position snapshot unavailable")
        result["broker_verified"] = True
        result["broker_position_count"] = len(rows)
    except (BrokerUnavailable, httpx.HTTPError, ValueError, TypeError, AttributeError):
        result["blockers"].append("Broker positions unavailable or demo identity unverified")
    if result["unresolved_orders"]:
        result["blockers"].append("Unresolved reservations require ticket/deal-history correlation before clearing")
    if result["broker_position_count"]:
        result["blockers"].append("Open positions require broker protection and origin verification")
    if result["journal_available"] and result["broker_verified"] and not result["unresolved_orders"] and result["broker_position_count"] == 0:
        result["reconciled"] = True
    result["note"] = "Flat account with no pending journal records is a clean snapshot, not proof that an earlier uncertain order never executed."
    return result


@router.get("/auto-trade/broker-verification")
async def mt5_demo_broker_verification():
    """Read-only broker evidence. GET requests cannot prove order acceptance."""
    from .tickerall_demo_transport import get_demo_account, _request, BrokerUnavailable
    account_id = _account_id()
    result = {
        "mode": "DEMO_ONLY", "read_only": True, "order_submitted": False,
        "demo_account_verified": False, "mt5_broker_verified": False,
        "session_ready": False, "positions_verified": False,
        "open_position_count": None, "symbol_roster_verified": False,
        "broker_permissions_verified": False, "protected_order_acceptance_verified": False,
        "stop_loss_readback_verified": False, "take_profit_readback_verified": False,
        "execution_enabled": False, "blockers": [],
    }
    try:
        account = await get_demo_account(account_id)
        roster = await _request("GET", "/v1/accounts")
        if not isinstance(roster, list):
            raise BrokerUnavailable("Account roster unavailable")
        row = next((r for r in roster if isinstance(r, dict) and r.get("id") == account_id), None)
        if not row or row.get("isDemo") is not True:
            raise BrokerUnavailable("Roster did not verify demo account")
        result["demo_account_verified"] = True
        result["mt5_broker_verified"] = (
            str(row.get("broker", "")).lower() == "mt5"
            and str(account.get("broker", "")).lower() == "mt5")
        result["session_ready"] = bool(
            result["mt5_broker_verified"] and row.get("hot") is True
            and str(row.get("status", "")).lower() in ("online", "connected")
            and str(account.get("status", "")).lower() == "online")
        positions = await _request("GET", f"/v1/accounts/{account_id}/positions")
        rows = positions if isinstance(positions, list) else positions.get("positions")
        if not isinstance(rows, list):
            raise BrokerUnavailable("Position snapshot unavailable")
        result["positions_verified"] = True
        result["open_position_count"] = len(rows)
        symbols = await _request("GET", f"/v1/accounts/{account_id}/symbols")
        result["symbol_roster_verified"] = isinstance(symbols, (dict, list)) and bool(symbols)
    except (BrokerUnavailable, httpx.HTTPError, ValueError, TypeError, AttributeError):
        result["blockers"].append("Broker read-only verification unavailable or incomplete")
    for field, message in (
        ("demo_account_verified", "Demo account identity unverified"),
        ("mt5_broker_verified", "MT5 broker identity unverified"),
        ("session_ready", "Hot online MT5 session unverified"),
        ("positions_verified", "Open-position snapshot unverified"),
        ("symbol_roster_verified", "Broker symbol roster unverified"),
        ("broker_permissions_verified", "Broker order permission not verified"),
        ("protected_order_acceptance_verified", "Protected demo order acceptance not tested"),
        ("stop_loss_readback_verified", "Broker stop-loss read-back not tested"),
        ("take_profit_readback_verified", "Broker take-profit read-back not tested"),
    ):
        if not result[field]:
            result["blockers"].append(message)
    return result


@router.get("/preflight/session")
async def forex_session_preflight():
    """Read-only broker session verification. Never authorizes execution."""
    from .forex_demo_preflight import _read, validate_session, PreflightRejected
    from .tickerall_demo_transport import BrokerUnavailable
    try:
        account_id = _account_id()
        roster = await _read("/v1/accounts")
        account = await _read("/v1/accounts/" + account_id)
        result = validate_session(account, roster, account_id)
        return {"account_id": account_id, "session_ready": result["session_ready"],
                "verified_demo": result["verified_demo"],
                "open_positions": result["open_positions"],
                "trading_permission_verified": False,
                "protective_stop_verified": False,
                "execution_enabled": False,
                "next_step": "Verify broker symbol specification, fresh quote, stop loss, trading permission and durable reconciliation before any order."}
    except (ValueError, PreflightRejected, BrokerUnavailable) as exc:
        raise HTTPException(422, "MT5 session preflight blocked: " + str(exc)) from exc
    except (httpx.HTTPError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "TickerAll session preflight unavailable; broker execution remains disabled") from exc


@router.get("/candles/{symbol}")
async def forex_candles(symbol: str, timeframe: str = "M30", hours: int = 72):
    market = symbol.upper()
    if market not in PAIRS or timeframe not in {"M15", "M30", "H1", "H4", "D1"} or not (24 <= hours <= 720):
        raise HTTPException(422, "Unsupported Forex market, timeframe or lookback")
    try:
        # Verify account is demo before accessing broker-specific candles.
        account = await _tickerall_get("/v1/accounts/" + _account_id())
        if not isinstance(account, dict) or account.get("isDemo") is not True:
            raise ValueError("Demo-only Forex connection required")
        # TickerAll symbols are broker-native and may carry broker-specific
        # suffixes. Discover the catalogue instead of guessing from server name.
        account_id = _account_id()
        catalogue = await _tickerall_get("/v1/accounts/" + account_id + "/symbols")
        available = catalogue.get("symbols") if isinstance(catalogue, dict) else None
        broker_symbol = resolve_broker_forex_symbol(available, market)
        payload = await _tickerall_get("/v1/accounts/" + account_id + "/candles",
                                       {"symbol": broker_symbol, "timeframe": timeframe, "hours": hours})
        if not isinstance(payload, dict) or not isinstance(payload.get("candles"), list):
            raise ValueError("TickerAll candle response invalid")
        if payload.get("truncated") or payload.get("coverage") != "complete":
            raise ValueError("TickerAll candle history incomplete; research blocked")
        bars = payload["candles"]
        if len(bars) < 30:
            raise ValueError("Insufficient Forex candles for analysis")
        # TickerAll documents Unix seconds, but accept ISO-8601 timestamps too.
        seconds = {"M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}[timeframe]
        now = time.time()
        closed = []
        for bar in bars:
            if not isinstance(bar, dict):
                raise ValueError("TickerAll returned a malformed Forex candle")
            raw_timestamp = bar.get("timestamp")
            if isinstance(raw_timestamp, bool) or raw_timestamp is None:
                raise ValueError("TickerAll Forex candle timestamp is invalid")
            try:
                if isinstance(raw_timestamp, (int, float)):
                    stamp = float(raw_timestamp)
                    if not math.isfinite(stamp):
                        raise ValueError
                    if stamp > 1e11:
                        stamp /= 1000
                elif isinstance(raw_timestamp, str):
                    parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        raise ValueError
                    stamp = parsed.astimezone(timezone.utc).timestamp()
                else:
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                raise ValueError("TickerAll Forex candle timestamp is invalid") from None
            if stamp + seconds <= now:
                closed.append({**bar, "timestamp": stamp})
        if len(closed) < 30 or now - (closed[-1]["timestamp"] + seconds) > 2 * seconds:
            raise ValueError("Forex closed candles stale or insufficient")
        return {"symbol": market, "broker_symbol": broker_symbol, "timeframe": timeframe,
                "candles": closed[-120:], "count": len(closed[-120:]),
                "source": "TickerAll MT5 demo account",
                "execution": "research_only_no_order_placed"}
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except httpx.HTTPError as exc:
        raise HTTPException(503, _tickerall_http_error(exc, "reading Forex candles")) from exc


@router.get("/research/{symbol}")
async def forex_research(symbol: str, timeframe: str = "M30", hours: int = 168, include_council: bool = True):
    """Read-only Forex analysis using verified demo candles and existing council."""
    from .omonux_forex_intelligence import normalize_forex_candles, forex_research_signal, forex_risk_warning
    from .omonux_council import run_council
    from .main import current_ai_config

    candles_response = await forex_candles(symbol, timeframe, hours)
    try:
        normalized = normalize_forex_candles(candles_response["candles"])
        signal = forex_research_signal(normalized)
        risk_warning = forex_risk_warning(normalized, signal)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if signal["side"] == "HOLD":
        return {"symbol": symbol.upper(), "timeframe": timeframe, "signal": signal,
                "decision": "NO_TRADE", "risk_warning": risk_warning, "reason": "Insufficient directional evidence",
                "execution": "research_only_no_order_placed"}
    if not include_council:
        return {"symbol": symbol.upper(), "timeframe": timeframe, "signal": signal,
                "risk_warning": risk_warning, "decision": "TECHNICAL_RESEARCH",
                "execution": "research_only_no_order_placed"}
    base, key, model = current_ai_config()
    if not (base and key and model):
        raise HTTPException(503, "AI provider not configured; no council decision")
    try:
        council = await run_council(symbol.upper(), timeframe, normalized, signal,
                                    base, key, model, market_type="forex")
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    gate = council.get("execution_gate", {})
    agents = {item.get("id"): item for item in council.get("agents", []) if isinstance(item, dict)}
    advisor_roles = {}
    for role_id in ("strategy", "red_team"):
        vote = agents.get(role_id)
        advisor_roles[role_id] = ({key: vote.get(key) for key in
                                  ("id", "name", "stance", "confidence", "reason", "veto", "status")}
                                  if vote else {"status": "unavailable", "stance": "HOLD"})
    levels = signal.get("risk_levels", {})
    trade_plan = {
        "decision": (signal["side"] + "_CANDIDATE") if gate.get("manual_review_eligible") else "NO_TRADE",
        "side": signal["side"],
        "entry_reference": signal.get("latest_closed_price"),
        "stop_loss_reference": levels.get("stop_reference"),
        "take_profit_reference": levels.get("target_reference"),
        "reward_to_risk_reference": 2.0 if levels else None,
        "advisor_roles": advisor_roles,
        "manual_review_eligible": bool(gate.get("manual_review_eligible")),
        "order_submitted": False,
        "notice": "Entry is the last completed-candle close, not a live quote. Stop and target are research references; the broker must validate current prices, spread, stop distance and account-currency risk before any demo order.",
    }
    return {"symbol": symbol.upper(), "timeframe": timeframe, "signal": signal,
            "council": council, "trade_plan": trade_plan, "risk_warning": risk_warning,
            "execution": "research_only_no_order_placed"}


# Public macroeconomic intelligence: World Bank annual indicators. Read-only.
# This is historical context, NOT a live economic calendar or trade signal.
MACRO_COUNTRIES = {"US": "USA", "GB": "GBR", "EU": "EMU", "JP": "JPN", "CH": "CHE"}
MACRO_INDICATORS = {
    "inflation_consumer_pct": "FP.CPI.TOTL.ZG",
    "gdp_growth_pct": "NY.GDP.MKTP.KD.ZG",
    "unemployment_pct": "SL.UEM.TOTL.ZS",
}

@router.get("/macro-intelligence")
async def macro_intelligence():
    """Public World Bank macro series; partial failures are shown, never concealed."""
    from datetime import datetime, timezone
    import asyncio
    async def read_one(country: str, name: str, indicator: str):
        url = f"https://api.worldbank.org/v2/country/{country}/indicator/{indicator}"
        try:
            async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
                response = await client.get(url, params={"format":"json","per_page":15})
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload,list) or len(payload)<2 or not isinstance(payload[1],list):
                raise ValueError("Unexpected World Bank response")
            observations = [x for x in payload[1] if isinstance(x,dict) and isinstance(x.get("value"),(int,float)) and not isinstance(x.get("value"),bool)]
            if not observations:
                raise ValueError("No published observations")
            latest = max(observations,key=lambda x:int(x["date"]))
            return {"country":country,"indicator":name,"value":round(float(latest["value"]),3),"year":latest["date"],"status":"available"}
        except (httpx.HTTPError,ValueError,TypeError,KeyError):
            return {"country":country,"indicator":name,"status":"unavailable"}
    jobs = [(country,name,indicator) for country in MACRO_COUNTRIES.values() for name,indicator in MACRO_INDICATORS.items()]
    results = await asyncio.gather(*(read_one(*job) for job in jobs))
    return {"source":"World Bank Open Data API","source_url":"https://data.worldbank.org/",
            "retrieved_at":datetime.now(timezone.utc).isoformat(),
            "frequency":"annual","realtime":False,"trade_signal":"NONE",
            "trade_execution_enabled":False,
            "warning":"Historical annual macroeconomic observations. Do not interpret as breaking news, forecasts, current policy rates, or instructions to trade.",
            "observations":results}


@router.get("/exit-monitor")
async def forex_exit_monitor(profit_target_usd: float = 100, trailing_retrace_usd: float = 30):
    """Read-only demo exit assessment; NEVER claims broker closure or enforces stops.

    Peak floating profit is process-local and resets on restart. The broker remains
    authoritative for actual stop loss, take profit, and closed position status.
    """
    from datetime import datetime, timezone
    if not (1 <= profit_target_usd <= 100000 and 1 <= trailing_retrace_usd <= 100000):
        raise HTTPException(422, "Profit target and retracement must be between 1 and 100000 USD")
    snapshot = await forex_open_positions()
    if not hasattr(forex_exit_monitor, "_peaks"):
        forex_exit_monitor._peaks = {}
    peaks = forex_exit_monitor._peaks
    account_id = snapshot["account_id"]
    seen = set()
    results = []
    for p in snapshot["positions"]:
        ticket = p["ticket"]
        if not ticket:
            continue
        key = (account_id, ticket)
        seen.add(key)
        profit = p["profit"]
        if profit is None:
            results.append({"ticket":ticket,"symbol":p["symbol"],"status":"UNKNOWN_PNL","suggested_action":"VERIFY_IN_MT5","profit_usd":None,"peak_profit_usd":None,"drawdown_from_peak_usd":None,"stop_loss_status":p["stop_loss_status"],"take_profit_status":p["take_profit_status"]})
            continue
        peak = max(float(profit),peaks.get(key,float(profit)))
        peaks[key] = peak
        retrace = peak - float(profit)
        if profit >= profit_target_usd:
            action = "REVIEW_TAKE_PROFIT"
        elif peak >= profit_target_usd and retrace >= trailing_retrace_usd:
            action = "REVIEW_PROFIT_RETRACEMENT"
        elif profit < 0:
            action = "REVIEW_LOSS_AND_BROKER_STOP"
        else:
            action = "MONITOR"
        results.append({"ticket":ticket,"symbol":p["symbol"],"status":action,"suggested_action":action,
                        "profit_usd":profit,"peak_profit_usd":round(peak,2),
                        "drawdown_from_peak_usd":round(retrace,2),
                        "stop_loss_status":p["stop_loss_status"],"take_profit_status":p["take_profit_status"]})
    for key in list(peaks):
        if key[0] == account_id and key not in seen:
            del peaks[key]
    return {"mode":"read_only_advisory","broker_close_executed":False,
            "automatic_close_enabled":False,"profit_target_usd":profit_target_usd,
            "trailing_retrace_usd":trailing_retrace_usd,
            "retrieved_at":datetime.now(timezone.utc).isoformat(),
            "warning":"Advisory only. Does not place or close trades. Profit peaks reset on server restart; floating P/L may be stale. Broker-native SL/TP is required for actual protection.",
            "positions":results}


@router.get("/auto-trading/readiness")
async def demo_auto_trading_readiness():
    """Read-only, fail-closed readiness for autonomous demo order placement.

    Never probes by sending orders. Explicitly reports unverified prerequisites.
    """
    checks = [
        {"id":"demo_account","label":"MT5 demo account verified","passed":False,"detail":"Requires broker roster and account checks"},
        {"id":"broker_session","label":"Broker session online","passed":False,"detail":"Requires a hot connected MT5 demo session"},
        {"id":"protected_entry","label":"Broker-enforced stop loss on entry","passed":False,"detail":"Protected-order transport implemented; broker acceptance and SL read-back not yet demonstrated"},
        {"id":"take_profit","label":"Broker take-profit placement","passed":False,"detail":"TP validation and read-back implemented; no successful broker execution test recorded"},
        {"id":"close_position","label":"Close position API and read-back","passed":False,"detail":"Close transport implemented with idempotency key and broker read-back; real demo close not yet verified"},
        {"id":"risk_controls","label":"Durable risk limits and kill switch","passed":False,"detail":"Forex-specific persisted limits and monitoring not yet verified"},
        {"id":"news_signals","label":"Fresh economic-event and market feeds","passed":False,"detail":"Annual World Bank indicators are historical, not trading triggers"},
    ]
    account_id = None
    try:
        account_id = _account_id()
        roster = await _tickerall_get("/v1/accounts")
        account = await _tickerall_get("/v1/accounts/" + account_id)
        if isinstance(roster,list) and isinstance(account,dict):
            row = next((a for a in roster if isinstance(a,dict) and a.get("id")==account_id),None)
            verified = bool(row and row.get("isDemo") is True and account.get("isDemo") is True
                            and str(row.get("broker","")).lower()=="mt5" and str(account.get("broker","")).lower()=="mt5")
            checks[0]["passed"] = verified
            checks[0]["detail"] = "Confirmed by roster and account" if verified else "Not confirmed in both broker views"
            hot = bool(verified and row.get("hot") is True and str(row.get("status","")).lower() in ("online","connected")
                       and str(account.get("status","")).lower()=="online")
            checks[1]["passed"] = hot
            checks[1]["detail"] = "Connected demo session" if hot else "Session offline or unverified"
    except (ValueError,httpx.HTTPError,TypeError,AttributeError):
        pass
    # Independently verify SL and TP on existing demo positions. These are
    # broker read-back checks, not evidence that new entry orders are safe.
    checks.extend([
        {"id": "open_position_sl", "label": "Existing demo positions have broker stop loss",
         "passed": False, "detail": "No verified protected open positions yet"},
        {"id": "open_position_tp", "label": "Existing demo positions have broker take profit",
         "passed": False, "detail": "No verified take-profit levels on open positions yet"},
    ])
    if checks[0]["passed"] and checks[1]["passed"]:
        try:
            snapshot = await _tickerall_get("/v1/accounts/" + account_id + "/positions")
            positions = _normalize_demo_positions(snapshot)
            if positions:
                sl_ok = all(p["ticket"] and p["stop_loss_status"] == "set"
                            for p in positions)
                tp_ok = all(p["ticket"] and p["take_profit_status"] == "set"
                            for p in positions)
                checks[-2]["passed"] = bool(sl_ok)
                checks[-1]["passed"] = bool(tp_ok)
                checks[-2]["detail"] = (
                    f"Broker read-back confirms stop loss on all {len(positions)} open demo positions"
                    if sl_ok else "One or more open demo positions lack a verified broker stop loss"
                )
                checks[-1]["detail"] = (
                    f"Broker read-back confirms take profit on all {len(positions)} open demo positions"
                    if tp_ok else "One or more open demo positions lack a verified broker take profit"
                )
            else:
                checks[-2]["detail"] = "No open demo positions to verify"
                checks[-1]["detail"] = "No open demo positions to verify"
        except (ValueError, httpx.HTTPError, TypeError, AttributeError):
            checks[-2]["detail"] = "Broker position read-back unavailable"
            checks[-1]["detail"] = "Broker position read-back unavailable"
    # Confirm durable Forex risk storage only when the required persisted
    # controls are present. A database connection alone is not sufficient.
    try:
        import psycopg
        dsn = os.getenv("DATABASE_URL", "").strip()
        if account_id and dsn.startswith(("postgresql://", "postgres://")):
            with psycopg.connect(dsn, connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT to_regclass('agentforge.forex_demo_limits') IS NOT NULL"
                    )
                    has_limits = bool(cur.fetchone()[0])
                    if has_limits:
                        cur.execute(
                            "SELECT kill_switch, max_daily_loss_pct, max_open_positions, "
                            "max_trades_per_day FROM agentforge.forex_demo_limits "
                            "WHERE account_id = %s", (account_id,)
                        )
                        limits = cur.fetchone()
                        if limits and limits[0] is True and 0 < float(limits[1]) <= 2 and limits[2] == 1 and 1 <= limits[3] <= 5:
                            checks[5]["detail"] = "Persisted Neon limits found; broker-side enforcement and monitoring still require verification"
                        else:
                            checks[5]["detail"] = "Neon risk table exists; account-specific limits or emergency stop not verified"
    except Exception:
        # Risk evidence is unavailable: retain the failed readiness check.
        pass
    # An implemented transport is not proof of broker acceptance or durable risk enforcement.
    return {"mode":"MT5_DEMO_ONLY","automatic_entry_enabled":False,"automatic_exit_enabled":False,
            "orders_submitted":0,"ready":False,"checks":checks,
            "next_step":"Verify protected-entry and close-position broker contracts, reconciliation and durable risk limits before enabling unattended demo orders.",
            "notice":"Never infer profitability or broker execution from AI research or simulated orders."}


class AutoTradeRiskRequest(BaseModel):
    """Candidate generated by research, never an order authorization."""
    symbol: str
    side: str
    confidence: float = Field(ge=0, le=100, allow_inf_nan=False)
    spread_pips: float = Field(ge=0, allow_inf_nan=False)
    quote_age_seconds: float = Field(ge=0, allow_inf_nan=False)
    equity: float = Field(gt=0, allow_inf_nan=False)
    day_start_equity: float = Field(gt=0, allow_inf_nan=False)
    open_positions: int = Field(ge=0)
    trades_today: int = Field(ge=0)
    stop_loss_verified: bool = False
    take_profit_verified: bool = False
    broker_session_verified: bool = False
    signal_fresh: bool = False
    high_impact_news_window: bool = True


@router.post("/auto-trading/risk-preview")
def auto_trading_risk_preview(request: AutoTradeRiskRequest):
    """Deterministic conservative gate; no broker write and no permission escalation."""
    reasons = []
    if request.symbol not in PAIRS:
        reasons.append("Symbol outside supported pairs")
    if request.side not in ("BUY", "SELL"):
        reasons.append("Invalid trade direction")
    if request.confidence < 85:
        reasons.append("Signal confidence below 85")
    if request.spread_pips > MAX_SPREAD_PIPS:
        reasons.append("Spread too wide")
    if request.quote_age_seconds > MAX_QUOTE_AGE_SECONDS:
        reasons.append("Quote stale")
    if request.equity <= request.day_start_equity * 0.99:
        reasons.append("Daily drawdown limit of 1% reached")
    if request.open_positions >= 1:
        reasons.append("Existing position: no overlapping entries")
    if request.trades_today >= 3:
        reasons.append("Maximum 3 trades per day")
    if not request.stop_loss_verified or not request.take_profit_verified:
        reasons.append("Broker-enforced stop-loss and take-profit not verified")
    if not request.broker_session_verified:
        reasons.append("Demo broker session unverified")
    if not request.signal_fresh:
        reasons.append("Fresh market signal not verified")
    if request.high_impact_news_window:
        reasons.append("High-impact news safety window not cleared")
    return {"mode":"risk_preview_only","candidate_passes_policy":not reasons,
            "broker_execution_authorized":False,"order_submitted":False,
            "risk_per_trade_percent_max":0.25,"daily_drawdown_percent_max":1,
            "max_open_positions":1,"max_trades_per_day":3,
            "rejection_reasons":reasons,
            "warning":"A passing candidate does not enable execution. Broker order contract, server-side authenticated scheduler, durable risk ledger and reconciliation remain mandatory."}


@router.post("/auto-trade/emergency-stop")
async def mt5_demo_emergency_stop():
    """Owner-authenticated (app middleware), CSRF-protected, idempotent stop.

    This only persists a HALT for future demo order reservations. It never
    submits, cancels, or closes broker positions.
    """
    from .forex_neon_journal import NeonDemoJournal, DurableJournalUnavailable
    account_id = os.getenv("TICKERALL_ACCOUNT_ID", "")
    if not _ACCOUNT_RE.fullmatch(account_id):
        raise HTTPException(status_code=503, detail="MT5 demo account is not configured")
    try:
        journal = NeonDemoJournal()
        journal.set_halted(account_id, True)
        if not journal.is_halted(account_id):
            raise DurableJournalUnavailable("Halt read-back did not confirm")
    except DurableJournalUnavailable:
        raise HTTPException(status_code=503, detail="Unable to confirm persistent MT5 demo emergency stop")
    return {"emergency_stop_active": True, "auto_trade_enabled": False,
            "status": "HALTED", "message": "MT5 demo order reservations halted. Existing broker positions were not modified."}


@router.get("/auto-trade/research-scheduler")
async def mt5_research_scheduler_status():
    """Owner-only status; no broker execution or scheduler activation."""
    from .forex_research_scheduler import snapshot
    return snapshot()


@router.get("/auto-trade/demo-scheduler")
async def mt5_demo_scheduler_status():
    """Owner-only read-only monitoring status. Never enables orders."""
    from .forex_demo_scheduler import snapshot
    return snapshot()


@router.get("/auto-trade/readiness")
async def mt5_auto_trade_readiness():
    """Read-only, fail-closed status for the Forex dashboard.

    A broker connection is not evidence that autonomous execution is safe.
    Do not expose a writable enable switch until broker permissions, persistent
    limits, reconciliation, and protected-order acceptance are verified.
    """
    from .forex_neon_journal import NeonDemoJournal, DurableJournalUnavailable
    account_id = os.getenv("TICKERALL_ACCOUNT_ID", "")
    journal_ready = False
    snapshot = None
    if _ACCOUNT_RE.fullmatch(account_id):
        try:
            journal = NeonDemoJournal()
            snapshot = journal.safety_snapshot(account_id)
            journal_ready = True
        except (DurableJournalUnavailable, ValueError):
            pass
    daily_baseline = None
    if journal_ready:
        try:
            daily_baseline = journal.daily_equity_baseline(
                account_id, datetime.now(timezone.utc).date())
        except (DurableJournalUnavailable, ValueError):
            journal_ready = False
    halted = snapshot["emergency_stop_active"] if snapshot else True
    return {
        "mode": "mt5_demo",
        "auto_trade_enabled": False,
        "broker_execution_enabled": False,
        "emergency_stop_active": halted,
        "durable_journal_ready": journal_ready,
        "journal_safety": snapshot,
        "daily_risk_baseline": daily_baseline,
        "manual_approval_required": True,
        "status": "BLOCKED",
        "blockers": [
            "Automatic broker order scheduler is not connected",
            "Broker permissions and protected order acceptance are not verified",
            "Daily equity baseline not broker-verified" if daily_baseline is None else "Daily equity baseline stored; live drawdown and reconciliation not verified",
        ] + ([] if journal_ready else ["Neon order journal unavailable or not initialized"]) + (["Unreconciled MT5 demo order reservations require review"] if snapshot and snapshot["unresolved_order_count"] else []),
        "message": "MT5 auto trading is OFF. No broker orders will be submitted by this control.",
    }


@router.post("/auto-trade/daily-baseline")
async def record_mt5_demo_daily_baseline():
    """Persist today's starting equity from the verified MT5 demo account.

    This is a read-from-broker/write-to-Neon operation only. It does not
    submit, modify, or close any broker order. The journal preserves the
    first baseline for the UTC trading day and will not overwrite it.
    """
    from .forex_neon_journal import NeonDemoJournal, DurableJournalUnavailable
    from .tickerall_demo_transport import _request, get_demo_account, BrokerUnavailable
    try:
        account_id = _account_id()
        roster = await _request("GET", "/v1/accounts")
        account = await get_demo_account(account_id)
        row = next((item for item in roster if isinstance(item, dict)
                    and item.get("id") == account_id), None) if isinstance(roster, list) else None
        if (not row or row.get("isDemo") is not True
                or str(row.get("broker", "")).lower() != "mt5"
                or row.get("hot") is not True
                or str(row.get("status", "")).lower() not in ("online", "connected")
                or account.get("isDemo") is not True
                or str(account.get("broker", "")).lower() != "mt5"
                or str(account.get("status", "")).lower() != "online"):
            raise BrokerUnavailable("A hot, verified MT5 demo account is required")
        details = account.get("account")
        if not isinstance(details, dict):
            raise BrokerUnavailable("Broker account equity is unavailable")
        equity = details.get("equity")
        currency = details.get("currency")
        if isinstance(equity, bool) or equity is None or str(currency or "").upper() != "USD":
            raise BrokerUnavailable("Positive USD demo equity is required for this risk policy")
        journal = NeonDemoJournal()
        journal.initialize()
        baseline = journal.record_daily_equity_baseline(
            account_id, datetime.now(timezone.utc).date(), str(equity), currency)
        return {"mode": "MT5_DEMO_ONLY", "stored": True,
                "order_submitted": False, "baseline": baseline,
                "message": "Today's first broker-verified demo equity baseline is stored. This does not enable trading."}
    except (ValueError, BrokerUnavailable, DurableJournalUnavailable) as exc:
        raise HTTPException(503, str(exc)) from exc
    except (httpx.HTTPError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "Could not verify demo equity; baseline was not recorded") from exc


@router.get("/auto-trade/execution-preflight")
async def mt5_demo_execution_preflight(symbol: str = "EURUSDm"):
    """Read-only MT5 broker evidence; cannot unlock trading or submit orders."""
    from .tickerall_demo_transport import _request, get_demo_account, BrokerUnavailable
    from .forex_execution_evidence import symbol_evidence, quote_evidence
    allowed = {"EURUSDm", "GBPUSDm", "USDJPYm"}
    if symbol not in allowed:
        raise HTTPException(422, "Unsupported Exness demo symbol")
    result = {"mode": "DEMO_ONLY", "read_only": True, "order_submitted": False,
              "execution_authorized": False, "auto_trade_enabled": False,
              "symbol": symbol, "demo_verified": False, "session_ready": False,
              "specifications": {}, "specifications_verified": False,
              "quote": {}, "quote_verified": False,
              "trading_permissions_verified": False, "blockers": []}
    try:
        account_id = _account_id()
        account = await get_demo_account(account_id)
        roster = await _request("GET", "/v1/accounts")
        row = next((r for r in roster if isinstance(r, dict) and r.get("id") == account_id), None) if isinstance(roster, list) else None
        result["demo_verified"] = bool(row and row.get("isDemo") is True and
                                       str(row.get("broker", "")).lower() == "mt5")
        result["session_ready"] = bool(result["demo_verified"] and row.get("hot") is True and
                                        str(row.get("status", "")).lower() in ("online", "connected") and
                                        str(account.get("status", "")).lower() == "online")
        if result["session_ready"]:
            symbols = await _request("GET", f"/v1/accounts/{account_id}/symbols/{symbol}/spec")
            result["specifications"] = symbol_evidence(symbols, symbol)
            result["specifications_verified"] = bool(result["specifications"].get("spec_source") == "broker" and all(
                result["specifications"].get(k) is not None for k in (
                    "min_volume", "max_volume", "volume_step", "contract_size",
                    "tick_size", "tick_value", "stops_level")))
            # Provider quote route must be independently confirmed; unsupported
            # endpoints fail closed and are reported rather than guessed valid.
            try:
                quote_payload = await _request("GET", f"/v1/accounts/{account_id}/symbols/{symbol}/quote")
                result["quote"] = quote_evidence(quote_payload, symbol)
                result["quote_verified"] = bool(result["quote"])
            except (BrokerUnavailable, httpx.HTTPError, ValueError, TypeError):
                pass
            # Read-only metadata is not proof that a protected order can execute.
            result["trading_permissions_verified"] = False
    except (BrokerUnavailable, httpx.HTTPError, ValueError, TypeError, AttributeError):
        result["blockers"].append("Demo broker evidence unavailable")
    for field, reason in (
        ("demo_verified", "Demo account identity not verified"),
        ("session_ready", "Hot broker session not verified"),
        ("specifications_verified", "Complete broker lot, contract and stop specifications unavailable"),
        ("quote_verified", "Fresh timestamped bid/ask quote unavailable or provider route unsupported"),
        ("trading_permissions_verified", "Broker order permissions and protected execution not verified"),
    ):
        if not result[field]:
            result["blockers"].append(reason)
    return result
