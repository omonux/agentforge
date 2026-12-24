"""Opt-in, Binance Spot Testnet-only autonomous execution.

The worker is disabled by default, requires an explicit owner confirmation,
uses only the encrypted Binance Testnet key names and fixed Testnet host, and
fails closed on the shared emergency stop. AI selects BUY/SELL/HOLD only;
position size, order type, caps and exchange submission are deterministic.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
import threading
from decimal import Decimal, ROUND_DOWN

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import omonux_spot_testnet as spot
from .main import db, stamp
from .database import is_postgres

router = APIRouter(prefix="/api/v1/trading/spot-testnet/auto", tags=["Binance Spot Testnet Auto"])
AUTO_CONFIRMATION = "ENABLE BINANCE TESTNET AUTOTRADE"
AUTO_SYMBOL = "BTCUSDT"
AUTO_STAKE_USDT = Decimal("10")
AUTO_MIN_CONFIDENCE = 85
AUTO_MAX_TRADES_PER_DAY = 2
AUTO_COOLDOWN_SECONDS = 1800
_AUTO_LOCK = asyncio.Lock()
_AUTO_DDL_LOCK = threading.Lock()
_AUTO_DDL_LOCK_ID = 731904222


def ensure_auto_tables():
    with _AUTO_DDL_LOCK:
        with db() as conn:
            if is_postgres():
                conn.execute("SELECT pg_advisory_xact_lock(?)", (_AUTO_DDL_LOCK_ID,))
            conn.execute("""CREATE TABLE IF NOT EXISTS spot_testnet_auto_settings (
            id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
            exchange_name TEXT NOT NULL DEFAULT 'binance',
            symbol TEXT NOT NULL DEFAULT 'BTCUSDT', updated TEXT NOT NULL,
            lease_until INTEGER
        )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS spot_testnet_auto_events (
            id TEXT PRIMARY KEY, event_type TEXT NOT NULL, action TEXT,
            confidence INTEGER, details TEXT, order_id TEXT, created_at TEXT NOT NULL
        )""")
            conn.execute(
                "INSERT OR IGNORE INTO spot_testnet_auto_settings(id,enabled,exchange_name,symbol,updated) VALUES(1,0,'binance','BTCUSDT',?)",
                (stamp(),),
            )


def _settings():
    ensure_auto_tables()
    with db() as conn:
        row = conn.execute("SELECT * FROM spot_testnet_auto_settings WHERE id=1").fetchone()
    return dict(row) if row else {"enabled": 0, "exchange_name": "binance", "symbol": AUTO_SYMBOL}


def _event(kind: str, action=None, confidence=None, details=None, order_id=None):
    ensure_auto_tables()
    safe_details = str(details or "")[:500]
    with db() as conn:
        conn.execute(
            "INSERT INTO spot_testnet_auto_events(id,event_type,action,confidence,details,order_id,created_at) VALUES(?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), kind, action, confidence, safe_details, order_id, stamp()),
        )


def auto_status():
    settings = _settings()
    with db() as conn:
        events = conn.execute(
            "SELECT event_type,action,confidence,details,order_id,created_at FROM spot_testnet_auto_events ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
    try:
        with db() as conn:
            safety = conn.execute("SELECT emergency_stopped,reason,updated FROM trading_safety_state WHERE id=1").fetchone()
    except Exception:
        safety = None
    return {
        "enabled": bool(settings["enabled"]),
        "exchange": "Binance Spot Testnet",
        "symbol": AUTO_SYMBOL,
        "stake_per_trade_usdt": str(AUTO_STAKE_USDT),
        "minimum_ai_confidence": AUTO_MIN_CONFIDENCE,
        "max_trades_per_utc_day": AUTO_MAX_TRADES_PER_DAY,
        "cooldown_seconds": AUTO_COOLDOWN_SECONDS,
        "max_order_usdt": str(spot.MAX_ORDER),
        "combined_daily_notional_cap_usdt": str(spot.MAX_DAILY),
        "emergency_stop_active": bool(safety["emergency_stopped"]) if safety else True,
        "recent_events": [dict(row) for row in events],
        "mode": "TESTNET_ONLY",
    }


class AutoEnableRequest(BaseModel):
    confirmation: str = Field(min_length=20, max_length=80)


async def enable_auto(request: AutoEnableRequest):
    if request.confirmation != AUTO_CONFIRMATION:
        raise HTTPException(400, f'Type exactly "{AUTO_CONFIRMATION}" to enable autonomous Testnet trading.')
    diagnostic = await spot.operator_diagnostic("binance", AUTO_SYMBOL)
    if not diagnostic.get("ready_for_testnet_execution"):
        raise HTTPException(423, "Binance Spot Testnet is not ready. Review the diagnostic checks and emergency stop before enabling.")
    with db() as conn:
        conn.execute(
            "UPDATE spot_testnet_auto_settings SET enabled=1,updated=? WHERE id=1",
            (stamp(),),
        )
    _event("AUTO_ENABLED", details="Owner explicitly enabled Binance Spot Testnet autonomous mode.")
    return auto_status()


def disable_auto():
    ensure_auto_tables()
    with db() as conn:
        conn.execute(
            "UPDATE spot_testnet_auto_settings SET enabled=0,updated=? WHERE id=1",
            (stamp(),),
        )
    _event("AUTO_DISABLED", details="Autonomous Testnet mode disabled by owner.")
    return auto_status()


def _decision(raw: str) -> dict:
    if not isinstance(raw, str):
        raise ValueError("AI returned a non-text decision.")
    match = re.search(r"\{[\s\S]*\}", raw)
    if not match:
        raise ValueError("AI response did not contain the required JSON decision.")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("AI decision must be a JSON object.")
    action = str(data.get("action", "")).upper()
    confidence = data.get("confidence")
    if action not in ("BUY", "SELL", "HOLD"):
        raise ValueError("AI action must be BUY, SELL or HOLD.")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 100:
        raise ValueError("AI confidence must be a number from 0 to 100.")
    rationale = str(data.get("rationale", "")).strip()[:300]
    return {"action": action, "confidence": int(confidence), "rationale": rationale}


async def run_auto_cycle(ask_fn):
    """Run one strictly bounded AI decision and, if approved, one Testnet IOC order."""
    if _AUTO_LOCK.locked():
        return {"status": "SKIPPED", "reason": "Another Testnet cycle is already running."}
    async with _AUTO_LOCK:
        settings = _settings()
        if not settings["enabled"]:
            return {"status": "DISABLED", "order_submitted": False}
        # A database lease prevents duplicate cycles when the service has more
        # than one worker instance. An expired lease is safe after a restart.
        import time
        now = int(time.time())
        with db() as conn:
            claimed = conn.execute(
                "UPDATE spot_testnet_auto_settings SET lease_until=? WHERE id=1 AND enabled=1 AND (lease_until IS NULL OR lease_until<?)",
                (now + 300, now),
            ).rowcount
        if claimed != 1:
            return {"status": "SKIPPED", "reason": "Another instance owns the Testnet cycle lease.", "order_submitted": False}
        try:
            spot._assert_emergency_stop_clear()
            diagnostic = await spot.operator_diagnostic("binance", AUTO_SYMBOL)
            if not diagnostic.get("ready_for_testnet_execution"):
                with db() as conn:
                    conn.execute("UPDATE spot_testnet_auto_settings SET enabled=0,updated=? WHERE id=1", (stamp(),))
                _event("AUTO_DISABLED", details="Readiness diagnostic failed; owner must review and explicitly re-enable.")
                return {"status": "BLOCKED", "diagnostic": diagnostic, "order_submitted": False}

            key, secret = spot._credentials("binance")
            account = await spot._account("binance", key, secret)
            rules = await spot._market_rules("binance", AUTO_SYMBOL, key, secret)

            with db() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM spot_testnet_orders WHERE exchange_name='binance' AND state IN ('submitting','submitted','unknown') AND created_at>=?",
                    (spot._day_start(),),
                ).fetchone()[0]
                latest = conn.execute(
                    "SELECT created_at FROM spot_testnet_orders WHERE exchange_name='binance' AND state IN ('submitting','submitted','unknown') ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
                uncertain = conn.execute(
                    "SELECT COUNT(*) FROM spot_testnet_orders WHERE exchange_name='binance' AND state IN ('submitting','unknown')"
                ).fetchone()[0]
            if uncertain:
                with db() as conn:
                    conn.execute("UPDATE spot_testnet_auto_settings SET enabled=0,updated=? WHERE id=1", (stamp(),))
                _event("AUTO_DISABLED", details="An earlier order has an uncertain submission state; reconcile it before explicitly re-enabling.")
                return {"status": "BLOCKED", "reason": "Uncertain previous order requires reconciliation.", "order_submitted": False}
            if count >= AUTO_MAX_TRADES_PER_DAY:
                _event("AUTO_LIMIT", details="Daily autonomous Testnet trade count reached.")
                return {"status": "LIMIT_REACHED", "order_submitted": False}
            if latest:
                from datetime import datetime, timezone
                last = datetime.fromisoformat(str(latest["created_at"]).replace("Z", "+00:00"))
                if (datetime.now(timezone.utc) - last).total_seconds() < AUTO_COOLDOWN_SECONDS:
                    return {"status": "COOLDOWN", "order_submitted": False}

            klines = await spot._binance(
                "GET", "/api/v3/klines", key, secret,
                {"symbol": AUTO_SYMBOL, "interval": "5m", "limit": 60}, private=False,
            )
            import time
            if not isinstance(klines, list):
                raise ValueError("Binance Testnet returned malformed 5-minute candle data.")
            now_ms = int(time.time() * 1000)
            closed_klines = [
                row for row in klines
                if isinstance(row, (list, tuple)) and len(row) > 6 and int(row[6]) < now_ms
            ]
            if len(closed_klines) < 30:
                raise ValueError("Binance Testnet returned insufficient closed 5-minute candles.")
            if now_ms - int(closed_klines[-1][6]) > 10 * 60 * 1000:
                raise ValueError("Binance Testnet candle data is stale; no order will be considered.")
            candles = [
                {"open": row[1], "high": row[2], "low": row[3], "close": row[4], "volume": row[5]}
                for row in closed_klines[-60:]
            ]
            prompt = (
                "You are AgentForge's cautious Binance Spot Testnet signal analyst. "
                "Analyze only the supplied BTCUSDT 5-minute candles and current book. "
                "Return JSON only with keys action (BUY, SELL or HOLD), confidence (0-100), rationale (max 300 chars). "
                "Choose HOLD when evidence is mixed, stale or weak. Do not provide quantity, leverage, margin, prices to execute, "
                "or instructions to bypass risk controls. This is simulated Testnet trading, not a profit guarantee.\n"
                + json.dumps({"symbol": AUTO_SYMBOL, "bid": str(rules["bid"]), "ask": str(rules["ask"]), "candles": candles}, separators=(",", ":"))
            )
            raw = await ask_fn("research", prompt)
            decision = _decision(raw)
            action, confidence = decision["action"], decision["confidence"]
            if action == "HOLD" or confidence < AUTO_MIN_CONFIDENCE:
                _event("AI_HOLD", action, confidence, decision["rationale"] or "HOLD or confidence below threshold.")
                return {"status": "HOLD", "action": action, "confidence": confidence, "rationale": decision["rationale"], "order_submitted": False}

            base_balance = spot._free_balance("binance", account, "BTC")
            quote_balance = spot._free_balance("binance", account, "USDT")
            stake = min(AUTO_STAKE_USDT, spot.MAX_ORDER, quote_balance)
            if action == "BUY":
                if stake <= 0:
                    raise ValueError("No free USDT Testnet balance is available.")
                raw_qty = (stake / rules["price"] / rules["step"]).to_integral_value(rounding=ROUND_DOWN) * rules["step"]
            else:
                max_base_for_stake = AUTO_STAKE_USDT / rules["price"]
                raw_qty = min(base_balance, max_base_for_stake)
                raw_qty = (raw_qty / rules["step"]).to_integral_value(rounding=ROUND_DOWN) * rules["step"]
            if raw_qty <= 0 or raw_qty < rules["min_qty"]:
                raise ValueError("Available Testnet balance is below the BTCUSDT minimum quantity.")
            preview_result = await spot.preview(spot.Preview(
                exchange="binance", symbol=AUTO_SYMBOL, side=action, quantity=raw_qty
            ))
            # Autonomous mode uses the same one-time confirmation path and all
            # exchange/risk checks; no order is sent if any guard rejects it.
            order_result = await spot.confirm(spot.Confirm(
                preview_id=preview_result["preview_id"],
                confirmation=preview_result["confirmation_text"],
            ))
            _event("AUTO_ORDER_ACKNOWLEDGED", action, confidence, decision["rationale"], order_result.get("exchange_order_id"))
            return {
                "status": "ORDER_ACKNOWLEDGED", "action": action, "confidence": confidence,
                "rationale": decision["rationale"], "testnet_order": order_result,
                "order_submitted": True,
            }
        except HTTPException as exc:
            if exc.status_code in (423, 503):
                with db() as conn:
                    conn.execute("UPDATE spot_testnet_auto_settings SET enabled=0,updated=? WHERE id=1", (stamp(),))
                _event("AUTO_DISABLED", details=f"Safety or service guard blocked the worker ({exc.status_code}); owner review is required.")
            _event("AUTO_CYCLE_BLOCKED", details=str(exc.detail))
            return {"status": "BLOCKED", "reason": str(exc.detail), "order_submitted": False}
        except Exception as exc:
            _event("AUTO_CYCLE_ERROR", details=type(exc).__name__)
            return {"status": "ERROR", "reason": type(exc).__name__, "order_submitted": False}


async def scheduler(ask_fn):
    """Disabled-by-default background worker; each order is independently guarded."""
    ensure_auto_tables()
    while True:
        try:
            if _settings()["enabled"]:
                await run_auto_cycle(ask_fn)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _event("AUTO_SCHEDULER_ERROR", details=type(exc).__name__)
        await asyncio.sleep(60)


@router.get("/status")
def auto_status_route():
    return auto_status()


@router.post("/enable")
async def auto_enable_route(request: AutoEnableRequest):
    return await enable_auto(request)


@router.post("/disable")
def auto_disable_route():
    return disable_auto()
