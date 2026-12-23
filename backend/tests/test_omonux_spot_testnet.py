import asyncio
import sqlite3
from contextlib import contextmanager
from decimal import Decimal

from app import omonux_spot_testnet as spot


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


def _rules():
    return {
        "price": Decimal("50000"), "bid": Decimal("49990"), "ask": Decimal("50010"),
        "tick": Decimal("0.1"), "step": Decimal("0.00001"),
        "min_qty": Decimal("0.00001"), "max_qty": Decimal("10"),
        "min_notional": Decimal("5"),
    }


def _configure(monkeypatch, tmp_path, exchange):
    monkeypatch.setattr(spot, "db", _db_factory(tmp_path / f"{exchange}.db"))
    monkeypatch.setattr(spot, "_credentials", lambda _exchange: ("test-key", "test-secret"))
    async def account(_exchange, _key, _secret):
        return {"balances": []}
    async def rules(_exchange, _symbol, _key, _secret):
        return _rules()
    monkeypatch.setattr(spot, "_account", account)
    monkeypatch.setattr(spot, "_market_rules", rules)
    monkeypatch.setattr(spot, "_free_balance", lambda _exchange, _account, _asset: Decimal("100"))
    async def available(_key, _secret, _symbol, _side):
        return Decimal("100")
    monkeypatch.setattr(spot, "_bybit_spot_available", available)


def test_signatures_are_deterministic():
    params = spot._binance_sign("secret", {"symbol": "BTCUSDT", "timestamp": "1"})
    assert "signature" in params and len(params["signature"]) == 64
    first = spot._bybit_sign("secret", "1", "key", "payload")
    assert first == spot._bybit_sign("secret", "1", "key", "payload")
    assert len(first) == 64


def test_binance_preview_and_confirm_use_testnet_limit_ioc(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, "binance")
    result = asyncio.run(spot.preview(spot.Preview(
        exchange="binance", symbol="BTCUSDT", side="BUY", quantity=Decimal("0.0001")
    )))
    assert result["exchange"] == "Binance Spot Testnet"
    assert result["time_in_force"] == "IOC"
    assert Decimal(result["max_notional_usdt"]) <= Decimal("25")
    sent = {}
    async def send(method, path, key, secret, params=None, private=True):
        sent.update({"method": method, "path": path, "params": params})
        return {"orderId": 123, "status": "FILLED"}
    monkeypatch.setattr(spot, "_binance", send)
    confirmed = asyncio.run(spot.confirm(spot.Confirm(
        preview_id=result["preview_id"], confirmation=result["confirmation_text"]
    )))
    assert confirmed["submitted"] is True
    assert sent["path"] == "/api/v3/order"
    assert sent["params"]["type"] == "LIMIT"
    assert sent["params"]["timeInForce"] == "IOC"
    assert sent["params"]["newClientOrderId"].startswith("omx-")


def test_bybit_preview_and_confirm_use_spot_without_leverage(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, "bybit")
    result = asyncio.run(spot.preview(spot.Preview(
        exchange="bybit", symbol="BTCUSDT", side="SELL", quantity=Decimal("0.00011")
    )))
    assert result["exchange"] == "Bybit Spot Testnet"
    sent = {}
    async def send(method, path, key, secret, params=None, body=None, private=True):
        sent.update({"method": method, "path": path, "body": body})
        return {"orderId": "bybit-order-1"}
    monkeypatch.setattr(spot, "_bybit", send)
    confirmed = asyncio.run(spot.confirm(spot.Confirm(
        preview_id=result["preview_id"], confirmation=result["confirmation_text"]
    )))
    assert confirmed["submitted"] is True
    assert sent["path"] == "/v5/order/create"
    assert sent["body"]["category"] == "spot"
    assert sent["body"]["isLeverage"] == 0
    assert sent["body"]["orderType"] == "Limit"
    assert sent["body"]["timeInForce"] == "IOC"


def test_wrong_confirmation_does_not_submit(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, "binance")
    result = asyncio.run(spot.preview(spot.Preview(
        exchange="binance", symbol="BTCUSDT", side="BUY", quantity=Decimal("0.0001")
    )))
    async def should_not_send(*args, **kwargs):
        raise AssertionError("Order submission must not occur without exact confirmation.")
    monkeypatch.setattr(spot, "_binance", should_not_send)
    from fastapi import HTTPException
    try:
        asyncio.run(spot.confirm(spot.Confirm(
            preview_id=result["preview_id"], confirmation="wrong confirmation"
        )))
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Incorrect confirmation should be rejected.")


def test_ensure_tables_is_idempotent(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, "binance")
    spot.ensure_tables()
    spot.ensure_tables()
    with spot.db() as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='spot_testnet_orders'"
        ).fetchone()
    assert row is not None


def test_postgres_table_setup_uses_transaction_advisory_lock(monkeypatch):
    from contextlib import contextmanager

    statements = []

    class FakeConnection:
        def execute(self, sql, params=()):
            statements.append((sql, params))

    @contextmanager
    def fake_db():
        yield FakeConnection()

    monkeypatch.setattr(spot, "db", fake_db)
    monkeypatch.setattr(spot, "is_postgres", lambda: True)
    spot.ensure_tables()

    assert statements[0] == (
        "SELECT pg_advisory_xact_lock(?)", (spot._SPOT_TESTNET_DDL_LOCK_ID,)
    )
    assert "CREATE TABLE IF NOT EXISTS spot_testnet_orders" in statements[1][0]
