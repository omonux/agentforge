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
