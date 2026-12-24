import asyncio
import sqlite3
from contextlib import contextmanager

from fastapi import HTTPException

from app import omonux_spot_testnet_auto as auto


def _db_factory(path):
    @contextmanager
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()
    return connect


def _configure(monkeypatch, tmp_path):
    monkeypatch.setattr(auto, "db", _db_factory(tmp_path / "spot-auto.db"))
    with auto.db() as conn:
        conn.execute(
            "CREATE TABLE trading_safety_state (id INTEGER PRIMARY KEY, emergency_stopped INTEGER, reason TEXT, updated TEXT)"
        )
        conn.execute(
            "INSERT INTO trading_safety_state VALUES (1, 1, 'test stop', 'now')"
        )
    auto.ensure_auto_tables()


def test_autonomous_testnet_is_disabled_by_default(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    result = auto.auto_status()
    assert result["enabled"] is False
    assert result["mode"] == "TESTNET_ONLY"
    assert result["emergency_stop_active"] is True


def test_autonomous_enable_requires_readiness_and_does_not_clear_stop(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)

    async def diagnostic(*args, **kwargs):
        return {"ready_for_testnet_execution": False}

    monkeypatch.setattr(auto.spot, "operator_diagnostic", diagnostic)
    try:
        asyncio.run(auto.enable_auto(auto.AutoEnableRequest(confirmation=auto.AUTO_CONFIRMATION)))
    except HTTPException as exc:
        assert exc.status_code == 423
    else:
        raise AssertionError("Autonomous mode must not enable while Testnet readiness fails.")
    assert auto.auto_status()["enabled"] is False
    assert auto.auto_status()["emergency_stop_active"] is True


def test_autonomous_worker_does_not_call_ai_when_disabled(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)

    async def unexpected(*args, **kwargs):
        raise AssertionError("AI must not be called while autonomous mode is disabled.")

    result = asyncio.run(auto.run_auto_cycle(unexpected))
    assert result["status"] == "DISABLED"
    assert result["order_submitted"] is False


def test_ai_decision_schema_is_strict():
    assert auto._decision('{"action":"BUY","confidence":90,"rationale":"trend"}')["action"] == "BUY"
    assert auto._decision('{"action":"HOLD","confidence":99}')["action"] == "HOLD"
    for invalid in (
        '{"action":"LEVERAGE","confidence":99}',
        '{"action":"BUY","confidence":101}',
        '{"action":"BUY","confidence":"high"}',
        'not json',
    ):
        try:
            auto._decision(invalid)
        except (ValueError, TypeError):
            pass
        else:
            raise AssertionError(f"Invalid AI decision was accepted: {invalid}")



def test_autonomous_cycle_uses_ai_signal_but_deterministic_testnet_order_guards(monkeypatch, tmp_path):
    from decimal import Decimal

    _configure(monkeypatch, tmp_path)
    monkeypatch.setattr(auto.spot, "db", auto.db)
    auto.spot.ensure_tables()
    with auto.db() as conn:
        conn.execute("UPDATE spot_testnet_auto_settings SET enabled=1 WHERE id=1")
        # spot.ensure_tables() above created the persistent order table.

    async def diagnostic(*args, **kwargs):
        return {"ready_for_testnet_execution": True}

    async def account(*args, **kwargs):
        return {"canTrade": True, "balances": []}

    async def rules(*args, **kwargs):
        return {
            "price": Decimal("50000"), "bid": Decimal("49990"), "ask": Decimal("50010"),
            "step": Decimal("0.00001"), "min_qty": Decimal("0.00001"),
        }

    async def candles(*args, **kwargs):
        return [["0", "1", "2", "0.5", "1.5", "10", str(int(__import__("time").time() * 1000) - 1000)]] * 60

    def available(exchange, acct, asset):
        return Decimal("100") if asset == "USDT" else Decimal("0.01")

    preview_calls = []
    confirm_calls = []

    async def make_preview(request):
        preview_calls.append(request)
        return {"preview_id": "12345678-1234-1234-1234-123456789012", "confirmation_text": "CONFIRM BINANCE TESTNET BUY BTCUSDT"}

    async def submit_confirm(request):
        confirm_calls.append(request)
        return {"exchange_order_id": "test-order-123"}

    monkeypatch.setattr(auto.spot, "_assert_emergency_stop_clear", lambda: None)
    monkeypatch.setattr(auto.spot, "operator_diagnostic", diagnostic)
    monkeypatch.setattr(auto.spot, "_credentials", lambda _exchange: ("test-key", "test-secret"))
    monkeypatch.setattr(auto.spot, "_account", account)
    monkeypatch.setattr(auto.spot, "_market_rules", rules)
    monkeypatch.setattr(auto.spot, "_binance", candles)
    monkeypatch.setattr(auto.spot, "_free_balance", available)
    monkeypatch.setattr(auto.spot, "preview", make_preview)
    monkeypatch.setattr(auto.spot, "confirm", submit_confirm)

    async def ai(_agent, _prompt):
        return '{"action":"BUY","confidence":92,"rationale":"test signal"}'

    result = asyncio.run(auto.run_auto_cycle(ai))
    assert result["status"] == "ORDER_ACKNOWLEDGED"
    assert result["order_submitted"] is True
    assert len(preview_calls) == 1 and preview_calls[0].side == "BUY"
    assert len(confirm_calls) == 1
    assert confirm_calls[0].preview_id == "12345678-1234-1234-1234-123456789012"



def test_emergency_stop_disables_autonomous_worker_until_owner_reenables(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    with auto.db() as conn:
        conn.execute("UPDATE spot_testnet_auto_settings SET enabled=1 WHERE id=1")

    def stopped():
        raise HTTPException(423, "Emergency stop is active.")

    monkeypatch.setattr(auto.spot, "_assert_emergency_stop_clear", stopped)

    async def should_not_call_ai(*args, **kwargs):
        raise AssertionError("AI must not be called while emergency stop is active.")

    result = asyncio.run(auto.run_auto_cycle(should_not_call_ai))
    assert result["status"] == "BLOCKED"
    assert auto.auto_status()["enabled"] is False
    assert auto.auto_status()["emergency_stop_active"] is True
