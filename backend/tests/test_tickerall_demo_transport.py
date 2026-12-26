"""No real broker requests; transport stays disconnected from API routes."""
import asyncio
import uuid
import pytest
from app import tickerall_demo_transport as broker

def test_demo_transport_requires_explicit_permission(monkeypatch):
    monkeypatch.delenv("TICKERALL_DEMO_EXECUTION_TRANSPORT", raising=False)
    with pytest.raises(broker.BrokerUnavailable, match="not authorized"):
        asyncio.run(broker.submit_demo_market_order("cmwb1b0fi0kaio9012c9azw6n",
                    symbol="EURUSD", side="BUY", volume=.01,
                    idempotency_key=str(uuid.uuid4())))

def test_no_live_account_accepted(monkeypatch):
    async def live(_):
        return {"account": {"isDemo": False, "is_demo": False}}
    monkeypatch.setattr(broker, "_request", lambda *args, **kwargs: live(args))
    with pytest.raises(broker.BrokerUnavailable, match="demo"):
        asyncio.run(broker.get_demo_account("cmwb1b0fi0kaio9012c9azw6n"))

def test_invalid_account_identifier():
    with pytest.raises(ValueError, match="account ID"):
        broker._id("../sessions")

def test_invalid_order_arguments_fail_before_broker_call(monkeypatch):
    monkeypatch.setenv("TICKERALL_DEMO_EXECUTION_TRANSPORT", "enabled")
    for kwargs in ({"symbol": "../evil", "side": "BUY", "volume": .01},
                   {"symbol": "EURUSD", "side": "HOLD", "volume": .01},
                   {"symbol": "EURUSD", "side": "BUY", "volume": 0}):
        with pytest.raises(ValueError):
            asyncio.run(broker.submit_demo_market_order(
                "cmwb1b0fi0kaio9012c9azw6n",
                idempotency_key=str(uuid.uuid4()), **kwargs))

def test_root_demo_flag_is_accepted(monkeypatch):
    async def demo(*args, **kwargs):
        return {"isDemo": True, "account": {"currency": "USD"}}
    monkeypatch.setattr(broker, "_request", demo)
    data = asyncio.run(broker.get_demo_account("cmwb1b0fi0kaio9012c9azw6n"))
    assert data["isDemo"] is True

def test_unverified_demo_flag_fails_closed(monkeypatch):
    async def unknown(*args, **kwargs):
        return {"account": {"currency": "USD"}}
    monkeypatch.setattr(broker, "_request", unknown)
    with pytest.raises(broker.BrokerUnavailable, match="demo"):
        asyncio.run(broker.get_demo_account("cmwb1b0fi0kaio9012c9azw6n"))

def test_even_enabled_transport_never_submits_unprotected_order(monkeypatch):
    monkeypatch.setenv("TICKERALL_DEMO_EXECUTION_TRANSPORT", "enabled")
    async def forbidden(*args, **kwargs):
        raise AssertionError("Broker network request must not happen")
    monkeypatch.setattr(broker, "_request", forbidden)
    with pytest.raises(ValueError, match="stop loss"):
        asyncio.run(broker.submit_demo_market_order(
            "cmwb1b0fi0kaio9012c9azw6n", symbol="EURUSD", side="BUY",
            volume=0.01, idempotency_key=str(uuid.uuid4())))

@pytest.mark.parametrize("pending", [{"orders": [{"ticket": 44}]}, {}, [], {"orders": None}])
def test_pending_or_unverified_orders_block_entry(monkeypatch, pending):
    requests = install_order_broker(monkeypatch, pending=pending)
    with pytest.raises(broker.BrokerUnavailable, match="Pending orders"):
        submit_protected_order()
    assert not any(method == "POST" for method, path in requests)


def install_order_broker(monkeypatch, *, pending=None, position_volume=0.01):
    monkeypatch.setenv("TICKERALL_DEMO_EXECUTION_TRANSPORT", "enabled")
    requests = []
    position_reads = 0
    async def request(method, path, **kwargs):
        nonlocal position_reads
        requests.append((method, path))
        if path == "/v1/accounts/demo12345":
            return {"isDemo": True, "broker": "mt5", "status": "online", "account": {}}
        if path == "/v1/accounts":
            return [{"id": "demo12345", "isDemo": True, "broker": "mt5", "hot": True, "status": "online"}]
        if path.endswith('/positions'):
            position_reads += 1
            return {"positions": [] if position_reads == 1 else [{
                "ticket": 123, "symbol": "EURUSDm", "side": "BUY",
                "volume": position_volume, "stopLoss": 1.09, "takeProfit": 1.12}]}
        if path.endswith('/orders') and method == 'GET':
            return {"orders": []} if pending is None else pending
        if path.endswith('/orders') and method == 'POST':
            return {"status": "open", "ticket": 123}
        raise AssertionError((method, path))
    monkeypatch.setattr(broker, '_request', request)
    return requests


def submit_protected_order():
    return asyncio.run(broker.submit_demo_market_order(
        'demo12345', symbol='EURUSDm', side='BUY', volume=0.01,
        stop_loss=1.09, take_profit=1.12, idempotency_key=str(uuid.uuid4())))


@pytest.mark.parametrize('volume', [0.02, None, True, float('nan')])
def test_unverified_fill_volume_is_not_acknowledged(monkeypatch, volume):
    install_order_broker(monkeypatch, position_volume=volume)
    with pytest.raises(broker.BrokerUnavailable, match='volume'):
        submit_protected_order()


def test_protected_order_confirms_volume_and_stops(monkeypatch):
    requests = install_order_broker(monkeypatch)
    result = submit_protected_order()
    assert result['confirmed_open'] is True
    assert sum(method == 'POST' for method, path in requests) == 1


def test_failure_after_order_request_is_not_reported_as_unsent(monkeypatch):
    install_order_broker(monkeypatch, position_volume=0.02)
    with pytest.raises(broker.BrokerUnavailable) as caught:
        submit_protected_order()
    assert not isinstance(caught.value, broker.OrderNotSent)



def test_closed_trade_history_uses_trades_list_and_correct_endpoint(monkeypatch):
    paths = []
    async def demo(_):
        return {"isDemo": True, "broker": "mt5", "account": {}}
    async def request(method, path, **kwargs):
        paths.append((method, path))
        return {"trades": [{"ticket": "123", "complete": True}],
                "hasMore": False, "coverage": None}
    monkeypatch.setattr(broker, "get_demo_account", demo)
    monkeypatch.setattr(broker, "_request", request)
    result = asyncio.run(broker.read_demo_trade_history(
        "demo12345", from_time="2026-12-22T10:00:00+00:00"))
    assert result["trades"][0]["ticket"] == "123"
    assert result["complete_page_set"] is True
    assert paths[0][0] == "GET"
    assert paths[0][1].startswith("/v1/accounts/demo12345/history?")
    assert "limit=5000" in paths[0][1]


def test_closed_trade_history_paginates_using_next_cursor(monkeypatch):
    calls = []
    async def demo(_):
        return {"isDemo": True, "broker": "mt5", "account": {}}
    async def request(method, path, **kwargs):
        calls.append(path)
        if len(calls) == 1:
            return {"trades": [{"ticket": "124"}], "hasMore": True,
                    "nextCursor": "next-page"}
        return {"trades": [{"ticket": "123"}], "hasMore": False,
                "nextCursor": None}
    monkeypatch.setattr(broker, "get_demo_account", demo)
    monkeypatch.setattr(broker, "_request", request)
    result = asyncio.run(broker.read_demo_trade_history("demo12345"))
    assert [row["ticket"] for row in result["trades"]] == ["124", "123"]
    assert len(calls) == 2
    assert "cursor=next-page" in calls[1]


def test_partial_history_coverage_fails_closed(monkeypatch):
    async def demo(_):
        return {"isDemo": True, "broker": "mt5", "account": {}}
    async def request(*args, **kwargs):
        return {"trades": [], "hasMore": False,
                "coverage": "partial", "coverageReason": "history_still_loading"}
    monkeypatch.setattr(broker, "get_demo_account", demo)
    monkeypatch.setattr(broker, "_request", request)
    with pytest.raises(broker.BrokerUnavailable, match="coverage"):
        asyncio.run(broker.read_demo_trade_history("demo12345"))


def test_malformed_history_envelope_fails_closed(monkeypatch):
    async def demo(_):
        return {"isDemo": True, "broker": "mt5", "account": {}}
    async def request(*args, **kwargs):
        return {"deals": [], "hasMore": False}
    monkeypatch.setattr(broker, "get_demo_account", demo)
    monkeypatch.setattr(broker, "_request", request)
    with pytest.raises(broker.BrokerUnavailable, match="trades list"):
        asyncio.run(broker.read_demo_trade_history("demo12345"))
