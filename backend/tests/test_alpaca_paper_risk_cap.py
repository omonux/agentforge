from decimal import Decimal

import pytest
from fastapi import HTTPException

from app import main  # Import the application first to complete its router imports.
from app.alpaca_paper_auto import _paper_levels
from app.omonux_live_account import _validate_paper_risk


@pytest.mark.parametrize("entry", [Decimal("728.35"), Decimal("999.99"), Decimal("1.00")])
def test_automatic_spy_levels_keep_planned_risk_at_or_below_five(entry):
    levels = _paper_levels(entry)

    assert levels is not None
    stop, target, planned_risk = levels
    assert stop < entry < target
    assert planned_risk == entry - stop
    assert planned_risk <= Decimal("5.00")
    assert target - entry >= planned_risk * 2


def test_manual_paper_order_risk_limit_accepts_five_dollars():
    risk = _validate_paper_risk(100, Decimal("10.00"), Decimal("9.95"))

    assert risk == Decimal("5.00")


def test_manual_paper_order_risk_limit_rejects_more_than_five_dollars():
    with pytest.raises(HTTPException) as error:
        _validate_paper_risk(100, Decimal("10.00"), Decimal("9.949"))

    assert error.value.status_code == 422
    assert "$5" in error.value.detail



def test_manual_alpaca_paper_bracket_is_blocked_by_shared_emergency_stop(monkeypatch):
    from app import main
    from app import omonux_live_account

    monkeypatch.setattr(main, "trading_safety_status", lambda: {"emergency_stopped": True})
    monkeypatch.setattr(
        omonux_live_account,
        "read_secret",
        lambda _name: pytest.fail("credentials must not be read while the emergency stop is active"),
    )
    order = omonux_live_account.AlpacaPaperBracket(
        symbol="SPY",
        quantity=1,
        entry_limit=Decimal("100.00"),
        stop_loss=Decimal("99.95"),
        take_profit=Decimal("101.00"),
        client_order_id="af-paper-" + "a" * 32,
    )

    with pytest.raises(HTTPException) as error:
        import asyncio
        asyncio.run(omonux_live_account.alpaca_paper_bracket(order))

    assert error.value.status_code == 423
    assert "emergency stop" in error.value.detail.lower()
