"""Opt-in, research-only Forex scheduler. Never submits broker orders.

The scheduler is deliberately separate from MT5 execution permissions. It
requires FOREX_RESEARCH_SCHEDULER_ENABLED=true, runs one cycle at a time,
and records only non-sensitive operational status in process memory.
"""
import asyncio
import os
from datetime import datetime, timezone

PAIRS = ("EURUSD", "GBPUSD", "USDJPY")
STATUS = {"enabled": False, "running": False, "last_cycle_at": None,
          "last_results": {}, "last_error": None, "last_started_at": None, "execution": "research_only_no_orders"}

def snapshot():
    return {**STATUS, "last_results": dict(STATUS["last_results"])}

async def run_cycle():
    from .omonux_forex import forex_research
    if STATUS["running"]:
        return
    STATUS["running"] = True
    STATUS["last_started_at"] = datetime.now(timezone.utc).isoformat()
    try:
        for pair in PAIRS:
            STATUS["last_results"][pair] = {"result": "scanning", "execution": "no_order_placed"}
            try:
                result = await asyncio.wait_for(forex_research(pair, timeframe="M30", hours=168), timeout=90)
                council = result.get("council") if isinstance(result.get("council"), dict) else {}
                agents = council.get("agents") if isinstance(council.get("agents"), list) else []
                risk = result.get("risk_warning") if isinstance(result.get("risk_warning"), dict) else {}
                plan = result.get("trade_plan") if isinstance(result.get("trade_plan"), dict) else {}
                STATUS["last_results"][pair] = {
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "result": "research_completed",
                    "execution": "no_order_placed",
                    "signal": str(result.get("signal", {}).get("side", "UNVERIFIED"))
                        if isinstance(result.get("signal"), dict) else "UNVERIFIED",
                    "council_decision": str(council.get("decision", result.get("decision", "NO_TRADE")))[:80],
                    "supporting_votes": council.get("supporting_votes"),
                    "completed_agents": council.get("completed_agents", len(agents)),
                    "agent_reviews": [{
                        "id": str(a.get("id", "agent"))[:80],
                        "name": str(a.get("name", a.get("id", "Agent")))[:80],
                        "stance": str(a.get("stance", "HOLD"))[:24],
                        "status": str(a.get("status", "unknown"))[:24],
                        "veto": a.get("veto") is True,
                        "reason": str(a.get("reason", "No explanation returned"))[:500],
                    } for a in agents if isinstance(a, dict)][:12],
                    "risk_level": str(risk.get("risk_level", "UNVERIFIED"))[:32],
                    "risk_reasons": [str(reason)[:300] for reason in risk.get("reasons", [])[:8]
                                     if isinstance(reason, str)],
                    "trade_review": str(plan.get("decision", result.get("decision", "NO_TRADE")))[:80],
                    "order_submitted": False,
                }
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Preserve only the controlled message from our own HTTP
                # routes; never expose arbitrary provider exception text.
                from fastapi import HTTPException
                reason = (str(exc.detail)[:200]
                          if isinstance(exc, HTTPException)
                          and isinstance(exc.detail, str)
                          else "Research request failed; check broker feed and AI configuration")
                STATUS["last_results"][pair] = {
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "result": "research_unavailable",
                    "execution": "no_order_placed",
                    "reason": reason,
                }
        STATUS["last_cycle_at"] = datetime.now(timezone.utc).isoformat()
        STATUS["last_error"] = None
    finally:
        STATUS["last_cycle_at"] = datetime.now(timezone.utc).isoformat()
        STATUS["running"] = False

async def research_scheduler():
    STATUS["enabled"] = os.getenv("FOREX_RESEARCH_SCHEDULER_ENABLED", "").lower() == "true"
    if not STATUS["enabled"]:
        return
    await asyncio.sleep(30)
    while True:
        try:
            await run_cycle()
        except asyncio.CancelledError:
            raise
        except Exception:
            STATUS["last_error"] = "Research scheduler cycle failed"
        await asyncio.sleep(max(300, int(os.getenv("FOREX_RESEARCH_INTERVAL_SECONDS", "1800"))))
