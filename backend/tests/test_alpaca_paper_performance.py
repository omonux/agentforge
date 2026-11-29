import asyncio

from app import main  # Complete the application's router imports first.
import app.alpaca_paper_auto as alpaca_paper_auto


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeAlpacaClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, **kwargs):
        if url.endswith("/v2/orders"):
            return FakeResponse([
                {"client_order_id": "af-auto-loss", "symbol": "SPY", "filled_qty": "1",
                 "filled_avg_price": "100", "legs": [{"status": "filled", "filled_qty": "1",
                 "filled_avg_price": "99", "filled_at": "2026-01-01T10:00:00Z"}]},
                {"client_order_id": "af-auto-win", "symbol": "SPY", "filled_qty": "1",
                 "filled_avg_price": "100", "legs": [{"status": "filled", "filled_qty": "1",
                 "filled_avg_price": "103", "filled_at": "2026-01-02T10:00:00Z"}]},
                {"client_order_id": "af-auto-open", "symbol": "SPY", "filled_qty": "1",
                 "filled_avg_price": "100", "legs": []},
                {"client_order_id": "af-paper-manual", "symbol": "SPY", "filled_qty": "1",
                 "filled_avg_price": "100", "legs": [{"status": "filled", "filled_qty": "1",
                 "filled_avg_price": "999", "filled_at": "2026-01-03T10:00:00Z"}]},
            ])
        if url.endswith("/v2/positions/SPY"):
            return FakeResponse({"current_price": "102"})
        raise AssertionError(f"Unexpected Alpaca endpoint: {url}")


def test_ai_paper_performance_separates_ai_pnl_from_manual_orders(monkeypatch):
    monkeypatch.setattr(alpaca_paper_auto, "_headers", lambda: {
        "APCA-API-KEY-ID": "paper-key", "APCA-API-SECRET-KEY": "paper-secret"
    })
    monkeypatch.setattr(alpaca_paper_auto.httpx, "AsyncClient", FakeAlpacaClient)
    monkeypatch.setattr(alpaca_paper_auto, "status", lambda: {"message": "AI assessment: BUY. Test."})

    result = asyncio.run(alpaca_paper_auto.performance())

    assert result["environment"] == "PAPER"
    assert result["realized_pnl_usd"] == 2.0
    assert result["unrealized_pnl_usd"] == 2.0
    assert result["ai_orders"] == 3
    assert result["closed_trades"] == 2
    assert result["winning_trades"] == 1
    assert result["losing_trades"] == 1
    assert result["open_positions"][0]["unrealized_pnl_usd"] == 2.0
    assert result["latest_ai_action"] == "AI assessment: BUY. Test."

