import unittest
from unittest.mock import AsyncMock, patch

from app.omonux_universe import UNIVERSE_SYMBOLS, scan_market_universe


class UniverseTests(unittest.IsolatedAsyncioTestCase):
    def test_universe_has_fifty_unique_symbols(self):
        self.assertEqual(len(UNIVERSE_SYMBOLS), 50)
        self.assertEqual(len(set(UNIVERSE_SYMBOLS)), 50)

    async def test_scan_is_bounded_and_returns_fail_closed_metadata(self):
        with (
            patch("app.omonux_universe.fetch_both_market_candles", new=AsyncMock(side_effect=RuntimeError("offline"))),
            patch("app.omonux_universe.fetch_market_candles", new=AsyncMock(side_effect=RuntimeError("offline"))),
            patch("app.omonux_universe.fetch_coinbase_research_candles", new=AsyncMock(side_effect=RuntimeError("offline"))),
        ):
            result = await scan_market_universe(max_symbols=4)
        self.assertEqual(result["markets_checked"], 4)
        self.assertEqual(result["markets_unavailable"], 4)
        self.assertEqual(result["top_candidates"], [])
        self.assertEqual(result["execution"], "research_and_paper_candidate_only")

    async def test_single_venue_fallback_is_visible_but_never_an_order_candidate(self):
        candles = [{"time": index, "close": 100 + index, "volume": 1000} for index in range(50)]
        with (
            patch("app.omonux_universe.fetch_both_market_candles", new=AsyncMock(side_effect=RuntimeError("rate limited"))),
            patch("app.omonux_universe.fetch_market_candles", new=AsyncMock(return_value=candles)) as fetch_one,
            patch("app.omonux_universe.fetch_coinbase_research_candles", new=AsyncMock()) as fetch_coinbase,
            patch("app.omonux_universe.build_signal", return_value={"side": "BUY", "directional_confidence": 88}),
        ):
            result = await scan_market_universe(max_symbols=1)
        self.assertEqual(fetch_one.await_args.args[0], "binance")
        fetch_coinbase.assert_not_awaited()
        row = result["markets"][0]
        self.assertEqual(row["status"], "research_only")
        self.assertTrue(row["research_eligible"])
        self.assertFalse(row["eligible"])
        self.assertEqual(result["markets_research_only"], 1)
        self.assertEqual(result["research_candidates"], [row])
        self.assertEqual(result["top_candidates"], [])

    async def test_coinbase_is_last_research_fallback(self):
        candles = [{"time": index, "close": 100 + index, "volume": 1000} for index in range(50)]
        with (
            patch("app.omonux_universe.fetch_both_market_candles", new=AsyncMock(side_effect=RuntimeError("both unavailable"))),
            patch("app.omonux_universe.fetch_market_candles", new=AsyncMock(side_effect=RuntimeError("rate limited"))),
            patch("app.omonux_universe.fetch_coinbase_research_candles", new=AsyncMock(return_value=("BTC-USD", candles))) as fetch_coinbase,
            patch("app.omonux_universe.build_signal", return_value={"side": "SELL", "directional_confidence": 77}),
        ):
            result = await scan_market_universe(max_symbols=1)
        fetch_coinbase.assert_awaited_once()
        self.assertEqual(result["markets"][0]["source"], "Coinbase BTC-USD USD proxy")
        self.assertEqual(result["research_candidates"][0]["signal"], "SELL")
        self.assertEqual(result["top_candidates"], [])


if __name__ == "__main__":
    unittest.main()
