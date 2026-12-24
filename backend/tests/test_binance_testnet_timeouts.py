"""Binance Spot Testnet timeout, retry and diagnostic regression tests (no network)."""
import asyncio
import hashlib
import hmac
import logging
import sqlite3
from contextlib import contextmanager
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import HTTPException

from app import omonux_spot_testnet as spot

KEY, SECRET = "unit-test-api-key", "unit-test-api-secret"
ACCOUNT = {"canTrade": True, "balances": [{"asset": "USDT", "free": "100", "locked": "0"}]}
RealAsyncClient = httpx.AsyncClient


def _exchange(monkeypatch, time_steps=(), account_steps=(), order_steps=(), skew_ms=0):
    """Fake the exchange. Each step is an exception class, a (status, body) pair or None."""
    calls = []
    steps = {"/api/v3/time": list(time_steps), "/api/v3/account": list(account_steps),
             "/api/v3/order": list(order_steps)}

    def handler(request):
        assert request.url.host == "testnet.binance.vision"
        calls.append(request)
        path = request.url.path
        step = steps[path].pop(0) if steps.get(path) else None
        if isinstance(step, type):
            raise step("simulated failure", request=request)
        if step is not None:
            status, body = step
            return httpx.Response(status, json=body)
        if path == "/api/v3/time":
            return httpx.Response(200, json={"serverTime": int(spot.time.time() * 1000) + skew_ms})
        if path == "/api/v3/account":
            return httpx.Response(200, json=ACCOUNT)
        if path == "/api/v3/exchangeInfo":
            return httpx.Response(200, json={"symbols": [{
                "symbol": "BTCUSDT", "status": "TRADING", "isSpotTradingAllowed": True,
                "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001", "maxQty": "10"},
                            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                            {"filterType": "NOTIONAL", "minNotional": "5"}]}]})
        if path == "/api/v3/ticker/bookTicker":
            return httpx.Response(200, json={"bidPrice": "49990", "askPrice": "50010"})
        return httpx.Response(200, json={"orderId": 1, "status": "FILLED"})

    monkeypatch.setattr(spot.httpx, "AsyncClient",
                        lambda **kwargs: RealAsyncClient(transport=httpx.MockTransport(handler), **kwargs))
    return calls


def _call(method="GET", path="/api/v3/account"):
    return asyncio.run(spot._binance(method, path, KEY, SECRET))


def _failure(method="GET", path="/api/v3/account"):
    with pytest.raises(spot.BinanceRequestError) as caught:
        _call(method, path)
    return caught.value


def _paths(calls):
    return [request.url.path for request in calls]


def _safety_db(monkeypatch, tmp_path):
    @contextmanager
    def connect():
        conn = sqlite3.connect(tmp_path / "testnet.db")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(spot, "db", connect)
    monkeypatch.setattr(spot, "is_postgres", lambda: False)
    monkeypatch.setattr(spot, "_credentials", lambda _exchange: (KEY, SECRET))
    with connect() as conn:
        conn.execute("CREATE TABLE trading_safety_state (id INTEGER PRIMARY KEY, emergency_stopped INTEGER, reason TEXT, updated TEXT)")
        conn.execute("INSERT INTO trading_safety_state VALUES (1, 1, 'test stop', 'now')")
    return connect


def test_server_time_timeout_is_bounded_and_blocks_signed_request(monkeypatch):
    calls = _exchange(monkeypatch, time_steps=[httpx.ReadTimeout] * 2)
    error = _failure()
    assert (error.status_code, error.stage, error.category) == (504, "server_time", "read_timeout")
    assert _paths(calls) == ["/api/v3/time"] * 2


def test_account_timeout_is_reported_separately_and_bounded(monkeypatch):
    calls = _exchange(monkeypatch, account_steps=[httpx.ReadTimeout] * 2)
    error = _failure()
    assert (error.status_code, error.stage, error.category) == (504, "account_request", "read_timeout")
    assert _paths(calls) == ["/api/v3/time", "/api/v3/account"] * 2


def test_time_and_account_use_separate_explicit_timeouts(monkeypatch):
    calls = _exchange(monkeypatch)
    _call()
    assert calls[0].extensions["timeout"] == {"connect": 5.0, "read": 5.0, "write": 5.0, "pool": 2.0}
    assert calls[1].extensions["timeout"] == {"connect": 5.0, "read": 15.0, "write": 5.0, "pool": 2.0}


@pytest.mark.parametrize("step", ["time_steps", "account_steps"])
def test_one_transient_timeout_recovers(monkeypatch, step):
    _exchange(monkeypatch, **{step: [httpx.ConnectTimeout]})
    assert _call()["canTrade"] is True


def test_successful_signed_request_corrects_clock_skew(monkeypatch):
    calls = _exchange(monkeypatch, skew_ms=-90000)
    assert _call()["canTrade"] is True
    assert _paths(calls) == ["/api/v3/time", "/api/v3/account"]
    params = dict(calls[1].url.params)
    signature = params.pop("signature")
    assert signature == hmac.new(SECRET.encode(), urlencode(params).encode(), hashlib.sha256).hexdigest()
    assert abs(int(params["timestamp"]) - (spot.time.time() * 1000 - 90000)) < 2000
    assert calls[1].headers["X-MBX-APIKEY"] == KEY


@pytest.mark.parametrize("status,code,category", [
    (401, -2015, "auth_rejected"), (400, -1021, "clock_skew"), (429, -1003, "rate_limited"),
    (451, 0, "restricted_location"), (503, None, "exchange_unavailable"),
])
def test_http_errors_are_categorised_and_not_retried(monkeypatch, status, code, category):
    calls = _exchange(monkeypatch, account_steps=[(status, {"code": code, "msg": f"bad {KEY} {SECRET}"})])
    error = _failure()
    assert (error.stage, error.category) == ("account_request", category)
    assert KEY not in error.detail and SECRET not in error.detail
    assert _paths(calls).count("/api/v3/account") == 1


@pytest.mark.parametrize("body", [{}, {"unexpected": True}, []])
def test_account_is_not_accepted_without_a_real_account_response(monkeypatch, body):
    _exchange(monkeypatch, account_steps=[(200, body)])
    assert _failure().category == "invalid_response"


def test_malformed_server_time_is_reported_not_raised(monkeypatch):
    _exchange(monkeypatch, time_steps=[(200, {})])
    error = _failure()
    assert (error.stage, error.category) == ("server_time", "invalid_response")


def test_logs_and_errors_do_not_leak_secrets_or_signatures(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    calls = _exchange(monkeypatch, account_steps=[None, (401, {"code": -2015, "msg": "denied"})])
    _call()
    error = _failure()
    signatures = [r.url.params["signature"] for r in calls if "signature" in r.url.params]
    assert signatures and "stage=account_request" in caplog.text
    for sensitive in [KEY, SECRET, *signatures]:
        assert sensitive not in caplog.text and sensitive not in error.detail
    assert error.__cause__ is None and error.__suppress_context__


@pytest.mark.parametrize("failure", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError])
def test_order_is_sent_once_and_reported_as_unknown(monkeypatch, failure):
    calls = _exchange(monkeypatch, order_steps=[failure])
    error = _failure("POST", "/api/v3/order")
    assert error.stage == "order_submission"
    assert "UNKNOWN" in error.detail and "No order was submitted" not in error.detail
    assert _paths(calls).count("/api/v3/order") == 1


def test_order_backend_timeout_from_binance_is_unknown(monkeypatch):
    _exchange(monkeypatch, order_steps=[(408, {"code": -1007, "msg": "Timeout waiting for backend."})])
    assert "UNKNOWN" in _failure("POST", "/api/v3/order").detail


def test_order_that_never_connected_is_reported_as_unsent(monkeypatch):
    calls = _exchange(monkeypatch, order_steps=[httpx.ConnectError])
    assert "No order was submitted" in _failure("POST", "/api/v3/order").detail
    assert _paths(calls).count("/api/v3/order") == 1


@pytest.mark.parametrize("failing,stage", [("time_steps", "server_time"), ("account_steps", "account_request")])
def test_diagnostic_reports_failed_stage_without_orders(monkeypatch, tmp_path, failing, stage):
    connect = _safety_db(monkeypatch, tmp_path)
    calls = _exchange(monkeypatch, **{failing: [httpx.ReadTimeout] * 2})
    result = asyncio.run(spot.operator_diagnostic())
    auth = result["checks"]["authentication"]
    assert (auth["status"], auth["stage"], auth["error_category"]) == ("FAIL", stage, "read_timeout")
    assert result["authenticated"] is False
    assert result["checks"]["spot_trading_permission"]["status"] == "NOT VERIFIED"
    assert result["checks"]["account_balances"]["status"] == "NOT VERIFIED"
    assert result["checks"]["market_rules"]["status"] == "PASS"
    assert result["emergency_stop"]["active"] is True and result["order_submitted"] is False
    assert all(request.method == "GET" for request in calls)
    assert "/api/v3/order" not in _paths(calls)
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM spot_testnet_orders").fetchone()[0] == 0
        assert conn.execute("SELECT emergency_stopped FROM trading_safety_state").fetchone()[0] == 1


def test_diagnostic_survives_binance_being_unavailable(monkeypatch, tmp_path):
    _safety_db(monkeypatch, tmp_path)

    async def unreachable(self, request, **kwargs):
        raise httpx.ConnectError("unreachable", request=request)

    monkeypatch.setattr(RealAsyncClient, "send", unreachable)
    result = asyncio.run(spot.operator_diagnostic())
    assert result["checks"]["authentication"]["error_category"] == "connect_error"
    assert result["checks"]["market_rules"]["status"] == "FAIL"
    assert result["ready_for_testnet_execution"] is False


def test_sapi_and_emergency_stop_protections_remain(monkeypatch, tmp_path):
    _safety_db(monkeypatch, tmp_path)
    calls = _exchange(monkeypatch)
    with pytest.raises(HTTPException) as blocked:
        _call("GET", "/sapi/v1/capital/config/getall")
    assert blocked.value.status_code == 403
    with pytest.raises(HTTPException) as stopped:
        spot._assert_emergency_stop_clear()
    assert stopped.value.status_code == 423
    assert calls == []
