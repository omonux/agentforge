"""Offline one-shot execution tests: no broker credentials or network calls."""
import asyncio
from types import SimpleNamespace
import pytest
from app import forex_demo_coordinator as coordinator
from app.tickerall_demo_transport import BrokerUnavailable, OrderNotSent
from app.forex_demo_risk import RiskRejected


class Journal:
    def __init__(self):
        self.states = []
        self.tickets = []
    def transition(self, key, before, after):
        self.states.append((key, before, after))
    def record_broker_ticket(self, key, ticket, order_ticket=None):
        self.tickets.append((key, ticket, order_ticket))
    def unresolved_orders(self, account_id):
        return [{
            "idempotency_key": "test-uuid", "signal_id": "signal-1",
            "status": "ACKNOWLEDGED", "created_at": "2026-12-22T10:00:00+00:00",
            "broker_ticket": "123", "broker_order_ticket": None,
        }]


def evidence():
    return SimpleNamespace(symbol="EURUSDm", side="BUY",
                           entry_price="1.1000", requested_volume="0.01",
                           stop_price="1.0980")


def setup(monkeypatch):
    journal = Journal()
    monkeypatch.setattr(coordinator, "reserve_approved_demo_signal",
                        lambda **kwargs: SimpleNamespace(reservation_key="test-uuid",
                                                          risk_amount="2.00"))
    return journal


def call(journal, submit, **changes):
    kwargs = dict(account_id="demo", signal_id="signal-1",
                  evidence=evidence(), journal=journal, symbol="EURUSDm",
                  side="BUY", volume=0.01, stop_loss=1.098,
                  take_profit=1.104, submit_order=submit)
    kwargs.update(changes)
    return asyncio.run(coordinator.execute_reserved_demo_once(**kwargs))


def test_confirmed_order_is_acknowledged(monkeypatch):
    journal = setup(monkeypatch)
    async def submit(*args, **kwargs):
        assert kwargs["idempotency_key"] == "test-uuid"
        return {"confirmed_open": True, "ticket": "123"}
    result = call(journal, submit)
    assert result["status"] == "ACKNOWLEDGED"
    assert [s[2] for s in journal.states] == ["SUBMITTING", "ACKNOWLEDGED"]


def test_timeout_becomes_unknown_and_not_retried(monkeypatch):
    journal = setup(monkeypatch)
    attempts = []
    async def submit(*args, **kwargs):
        attempts.append(1)
        raise TimeoutError("broker response lost")
    with pytest.raises(BrokerUnavailable, match="uncertain"):
        call(journal, submit)
    assert len(attempts) == 1
    assert [s[2] for s in journal.states] == ["SUBMITTING", "UNKNOWN"]


def test_unconfirmed_broker_result_becomes_unknown(monkeypatch):
    journal = setup(monkeypatch)
    async def submit(*args, **kwargs):
        return {"status": "pending"}
    with pytest.raises(BrokerUnavailable):
        call(journal, submit)
    assert journal.states[-1][2] == "UNKNOWN"


@pytest.mark.parametrize("changes", [
    {"symbol": "GBPUSDm"},
    {"side": "SELL"},
    {"volume": 0.02},
    {"stop_loss": 1.09},
    {"take_profit": 1.09},
])
def test_invalid_order_does_not_reserve(monkeypatch, changes):
    journal = setup(monkeypatch)
    async def submit(*args, **kwargs):
        pytest.fail("Order should not be submitted")
    with pytest.raises(RiskRejected):
        call(journal, submit, **changes)
    assert journal.states == []


def test_order_never_sent_is_rejected_not_unknown(monkeypatch):
    journal = setup(monkeypatch)
    monkeypatch.delenv("TICKERALL_DEMO_EXECUTION_TRANSPORT", raising=False)
    with pytest.raises(OrderNotSent, match="not authorized"):
        call(journal, None, account_id="demo12345")
    assert [s[2] for s in journal.states] == ["SUBMITTING", "REJECTED"]



def test_confirmed_order_persists_ticket_before_acknowledgement(monkeypatch):
    journal = setup(monkeypatch)
    async def submit(*args, **kwargs):
        return {"confirmed_open": True, "ticket": "123"}
    result = call(journal, submit)
    assert journal.tickets == [("test-uuid", "123", None)]
    assert journal.states[-1][2] == "ACKNOWLEDGED"
    assert result["ticket"] == "123"


def test_reconcile_keeps_open_position_unresolved(monkeypatch):
    journal = setup(monkeypatch)
    async def positions(_):
        return [{"ticket": "123"}]
    async def history(*args, **kwargs):
        pytest.fail("History is not needed while the exact position remains open")
    result = asyncio.run(coordinator.reconcile_unresolved_demo_order(
        account_id="demo12345", journal=journal,
        positions_reader=positions, history_reader=history))
    assert result["status"] == "OPEN"
    assert journal.states == []


def test_reconcile_requires_complete_closed_history(monkeypatch):
    journal = setup(monkeypatch)
    async def positions(_):
        return []
    async def history(_, *, from_time):
        assert from_time == "2026-12-22T10:00:00+00:00"
        return {"trades": [{"ticket": "123", "complete": True, "profit": 4.2,
                            "closeTime": "2026-12-22T10:30:00Z"}],
                "complete_page_set": True}
    result = asyncio.run(coordinator.reconcile_unresolved_demo_order(
        account_id="demo12345", journal=journal,
        positions_reader=positions, history_reader=history))
    assert result["status"] == "RECONCILED"
    assert journal.states == [("test-uuid", "ACKNOWLEDGED", "RECONCILED")]


@pytest.mark.parametrize("trade", [
    None,
    {"ticket": "123", "complete": False, "partial": True, "remainingVolume": 0.01},
    {"ticket": "123", "complete": False},
    {"ticket": "123", "complete": True, "remainingVolume": 0.01},
])
def test_reconcile_does_not_clear_partial_or_unconfirmed_trade(monkeypatch, trade):
    journal = setup(monkeypatch)
    async def positions(_):
        return []
    async def history(*args, **kwargs):
        return {"trades": [trade] if trade else [], "complete_page_set": True}
    result = asyncio.run(coordinator.reconcile_unresolved_demo_order(
        account_id="demo12345", journal=journal,
        positions_reader=positions, history_reader=history))
    assert result["status"] in ("STILL_UNRESOLVED",)
    assert journal.states == []


def test_reconcile_blocks_when_history_is_partial(monkeypatch):
    journal = setup(monkeypatch)
    async def positions(_):
        return []
    async def history(*args, **kwargs):
        return {"trades": [{"ticket": "123", "complete": True}],
                "complete_page_set": False}
    result = asyncio.run(coordinator.reconcile_unresolved_demo_order(
        account_id="demo12345", journal=journal,
        positions_reader=positions, history_reader=history))
    assert result["status"] == "BLOCKED"
    assert journal.states == []


def test_unknown_without_persisted_ticket_remains_blocked(monkeypatch):
    journal = setup(monkeypatch)
    async def positions(_):
        return []
    rows = journal.unresolved_orders("demo12345")
    rows[0]["broker_ticket"] = None
    journal.unresolved_orders = lambda account_id: rows
    result = asyncio.run(coordinator.reconcile_unresolved_demo_order(
        account_id="demo12345", journal=journal, positions_reader=positions))
    assert result["status"] == "BLOCKED"
    assert journal.states == []
