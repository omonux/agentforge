from fastapi.testclient import TestClient

from app import main
from app import omonux_live_account as alpaca


def test_manual_paper_order_rejects_unknown_ticker_before_order_submission(monkeypatch, tmp_path):
    class MissingAsset:
        status_code = 404

        def raise_for_status(self):
            return None

        def json(self):
            return {"message": "asset not found"}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.order_submitted = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, **kwargs):
            assert url.endswith("/v2/assets/SYP")
            return MissingAsset()

        async def post(self, *args, **kwargs):
            self.order_submitted = True
            raise AssertionError("An invalid ticker must be rejected before order submission.")

    monkeypatch.setattr(alpaca, "read_secret", lambda name: "paper-test-key")
    monkeypatch.setattr(alpaca.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(main, "DB", tmp_path / "paper-ticker-test.db")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-that-is-long-enough-123456")
    monkeypatch.setenv("ADMIN_PASSWORD", "strong-test-password-12345")
    monkeypatch.setenv("ADMIN_PASSWORD_SALT", "test-salt-0123456789abcdef")
    monkeypatch.setenv("COOKIE_SECURE", "false")

    with TestClient(main.app) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "owner", "password": "strong-test-password-12345",
        })
        assert login.status_code == 200
        client.headers.update({"X-CSRF-Token": client.cookies["agentforge_csrf"]})
        response = client.post("/api/v1/trading/live-account/alpaca/paper/bracket", json={
            "symbol": "SYP", "quantity": 1, "entry_limit": 1.00,
            "stop_loss": 0.36, "take_profit": 1.37,
            "client_order_id": "af-paper-0123456789abcdef0123456789abcdef",
        })

    assert response.status_code == 422, response.text
    assert "does not recognize the stock symbol SYP" in response.json()["detail"]
