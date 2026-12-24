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
    with spot.db() as conn:
        conn.execute(
            "CREATE TABLE trading_safety_state (id INTEGER PRIMARY KEY, emergency_stopped INTEGER, reason TEXT, updated TEXT)"
        )
        conn.execute(
            "INSERT INTO trading_safety_state (id, emergency_stopped, reason, updated) VALUES (1, 0, NULL, 'test')"
        )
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


def test_binance_testnet_does_not_require_nonexistent_withdraw_toggle(monkeypatch):
    async def account(*args, **kwargs):
        return {"canTrade": True, "canWithdraw": True, "balances": []}

    monkeypatch.setattr(spot, "_binance", account)
    result = asyncio.run(spot._account("binance", "test-key", "test-secret"))
    assert result["canTrade"] is True
    # Binance Spot Test Network has no transfer/withdrawal capability; the
    # canWithdraw account field must not be treated as an API-key permission.
    assert result["canWithdraw"] is True


def test_binance_testnet_blocks_sapi_paths(monkeypatch):
    from fastapi import HTTPException

    # The guard runs before any network client is created.
    try:
        asyncio.run(spot._binance("POST", "/sapi/v1/capital/withdraw/apply",
                                  "test-key", "test-secret"))
    except HTTPException as exc:
        assert exc.status_code == 403
        assert "/api" in exc.detail
    else:
        raise AssertionError("Binance /sapi endpoints must be blocked.")


def test_binance_diagnostic_reports_testnet_withdrawals_as_unavailable(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, "binance")
    with spot.db() as conn:
        conn.execute(
            "UPDATE trading_safety_state SET emergency_stopped=1, reason='test stop', updated='now' WHERE id=1"
        )

    async def account(_exchange, _key, _secret):
        return {
            "canTrade": True,
            "canWithdraw": True,
            "balances": [
                {"asset": "USDT", "free": "100", "locked": "0"},
                {"asset": "BTC", "free": "0.01", "locked": "0"},
            ],
        }

    async def signed_account(method, path, key, secret, params=None, private=True):
        assert method == "GET" and path == "/api/v3/account"
        return await account("binance", key, secret)

    monkeypatch.setattr(spot, "_binance", signed_account)
    result = asyncio.run(spot.operator_diagnostic("binance", "BTCUSDT"))
    assert result["authenticated"] is True
    assert result["spot_trading_permitted"] is True
    assert result["withdrawals_disabled"] is True
    assert result["withdrawal_safety"] == "NOT_APPLICABLE_TESTNET_NO_TRANSFER_OR_WITHDRAWAL_ENDPOINTS"
    assert "/sapi" in result["note"]
    assert result["emergency_stop"]["active"] is True
    assert result["order_submitted"] is False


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


def test_preview_is_blocked_by_emergency_stop(monkeypatch, tmp_path):
    from fastapi import HTTPException
    _configure(monkeypatch, tmp_path, "binance")
    with spot.db() as conn:
        conn.execute("UPDATE trading_safety_state SET emergency_stopped=1, reason='test stop' WHERE id=1")
    try:
        asyncio.run(spot.preview(spot.Preview(
            exchange="binance", symbol="BTCUSDT", side="BUY", quantity=Decimal("0.0001")
        )))
    except HTTPException as exc:
        assert exc.status_code == 423
        assert "test stop" in exc.detail
    else:
        raise AssertionError("Emergency stop must block a new Testnet preview.")


def test_confirm_rechecks_emergency_stop_before_submission(monkeypatch, tmp_path):
    from fastapi import HTTPException
    _configure(monkeypatch, tmp_path, "binance")
    preview = asyncio.run(spot.preview(spot.Preview(
        exchange="binance", symbol="BTCUSDT", side="BUY", quantity=Decimal("0.0001")
    )))
    with spot.db() as conn:
        conn.execute("UPDATE trading_safety_state SET emergency_stopped=1, reason='test stop' WHERE id=1")
    async def should_not_send(*args, **kwargs):
        raise AssertionError("Emergency stop must prevent the exchange order call.")
    monkeypatch.setattr(spot, "_binance", should_not_send)
    try:
        asyncio.run(spot.confirm(spot.Confirm(
            preview_id=preview["preview_id"], confirmation=preview["confirmation_text"]
        )))
    except HTTPException as exc:
        assert exc.status_code == 423
    else:
        raise AssertionError("Emergency stop must block confirmation.")




def test_binance_signed_request_uses_exchange_server_time(monkeypatch):
    sent = {}

    class TimeResponse:
        def raise_for_status(self): pass
        def json(self): return {"serverTime": int(spot.time.time() * 1000) + 120000}

    class AccountResponse:
        def raise_for_status(self): pass
        def json(self): return {"canTrade": True}

    class Client:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def get(self, url, **kwargs):
            assert url.endswith("/api/v3/time")
            return TimeResponse()
        async def request(self, method, url, params=None, headers=None, timeout=None):
            sent.update({"method": method, "url": url, "params": params, "headers": headers})
            return AccountResponse()

    monkeypatch.setattr(spot.httpx, "AsyncClient", Client)
    result = asyncio.run(spot._binance("GET", "/api/v3/account", "test-key", "test-secret"))
    assert result["canTrade"] is True
    assert int(sent["params"]["timestamp"]) >= int(spot.time.time() * 1000) + 119000
    assert sent["headers"]["X-MBX-APIKEY"] == "test-key"
    assert "signature" in sent["params"]

def test_binance_http_rejection_reports_safe_exchange_code(monkeypatch):
    from fastapi import HTTPException

    class Response:
        status_code = 401
        def raise_for_status(self):
            raise spot.httpx.HTTPStatusError("rejected", request=None, response=self)
        def json(self):
            return {"code": -2015, "msg": "Invalid API-key, IP, or permissions."}

    class TimeResponse:
        def raise_for_status(self): pass
        def json(self): return {"serverTime": int(spot.time.time() * 1000)}

    class Client:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def get(self, *args, **kwargs): return TimeResponse()
        async def request(self, *args, **kwargs): return Response()

    monkeypatch.setattr(spot.httpx, "AsyncClient", Client)
    try:
        asyncio.run(spot._binance("GET", "/api/v3/account", "private-key", "private-secret"))
    except HTTPException as exc:
        assert exc.status_code == 502
        assert "status=401" in exc.detail
        assert "code=-2015" in exc.detail
        assert "private-key" not in exc.detail
        assert "private-secret" not in exc.detail
    else:
        raise AssertionError("HTTP rejection must be surfaced as a diagnostic failure.")


def test_binance_timeout_is_distinguished_from_exchange_rejection(monkeypatch):
    from fastapi import HTTPException

    class Client:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def get(self, *args, **kwargs):
            raise spot.httpx.ReadTimeout("time request timed out")
        async def request(self, *args, **kwargs):
            raise AssertionError("Signed request must not be sent when time sync fails.")

    monkeypatch.setattr(spot.httpx, "AsyncClient", Client)
    try:
        asyncio.run(spot._binance("GET", "/api/v3/account", "private-key", "private-secret"))
    except HTTPException as exc:
        assert exc.status_code == 504
        assert "timed out" in exc.detail.lower()
        assert "private-key" not in exc.detail
        assert "private-secret" not in exc.detail
    else:
        raise AssertionError("Timeout must be distinguished from HTTP rejection.")



def test_binance_diagnostic_reports_market_failure_separately(monkeypatch, tmp_path):
    from fastapi import HTTPException
    _configure(monkeypatch, tmp_path, "binance")

    async def account(_exchange, _key, _secret):
        return {
            "canTrade": True,
            "balances": [
                {"asset": "USDT", "free": "75.00", "locked": "0"},
                {"asset": "BTC", "free": "0.002", "locked": "0"},
            ],
        }

    async def broken_rules(*args, **kwargs):
        raise HTTPException(503, "DNS connection failure")

    monkeypatch.setattr(spot, "_account", account)
    monkeypatch.setattr(spot, "_binance", lambda *args, **kwargs: None)
    monkeypatch.setattr(spot, "_market_rules", broken_rules)
    # Diagnostic intentionally calls the account endpoint directly so that
    # authentication and canTrade remain independently observable.
    async def direct_account(method, path, key, secret, params=None, private=True):
        assert path == "/api/v3/account"
        return await account("binance", key, secret)
    monkeypatch.setattr(spot, "_binance", direct_account)

    result = asyncio.run(spot.operator_diagnostic("binance", "BTCUSDT"))
    assert result["checks"]["authentication"]["status"] == "PASS"
    assert result["checks"]["spot_trading_permission"]["status"] == "PASS"
    assert result["checks"]["account_balances"]["status"] == "PASS"
    assert result["checks"]["market_rules"]["status"] == "FAIL"
    assert "DNS" in result["checks"]["market_rules"]["evidence"]
    assert result["order_submitted"] is False
    assert result["ready_for_testnet_execution"] is False


def test_binance_diagnostic_auth_failure_does_not_claim_permission(monkeypatch, tmp_path):
    from fastapi import HTTPException
    _configure(monkeypatch, tmp_path, "binance")

    async def rejected(*args, **kwargs):
        raise HTTPException(502, "Binance Spot Testnet HTTP rejection (status=401, code=-2015)")

    monkeypatch.setattr(spot, "_binance", rejected)
    result = asyncio.run(spot.operator_diagnostic("binance", "BTCUSDT"))
    assert result["checks"]["authentication"]["status"] == "FAIL"
    assert result["checks"]["spot_trading_permission"]["status"] == "NOT VERIFIED"
    assert result["checks"]["account_balances"]["status"] == "NOT VERIFIED"
    assert result["order_submitted"] is False
