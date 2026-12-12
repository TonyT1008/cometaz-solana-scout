import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app  # noqa: E402


def candles(closes, start_ts=1_700_000_000):
    out, prev = [], closes[0]
    for i, close in enumerate(closes):
        out.append({"ts": start_ts + i * 3600, "open": prev,
                    "high": max(prev, close) * 1.001,
                    "low": min(prev, close) * 0.999,
                    "close": close, "volume": 1000.0})
        prev = close
    return out


POOL = {"pool_address": "pool1", "token_address": "mint1", "symbol": "TEST",
        "name": "Test", "pair": "TEST / SOL", "dex": "raydium",
        "price_usd": 1.0, "reserve_usd": 500_000, "volume_24h_usd": 200_000,
        "fdv_usd": 2_000_000, "change_24h_pct": -2.0, "pool_created_at": None}
INFO = {"gt_score": 80, "mint_authority": "no", "freeze_authority": "no",
        "is_honeypot": False,
        "holders": {"distribution_percentage": {"top_10": "25.0"}}}


class TestAgent(unittest.TestCase):
    def test_bollinger_uses_population_sd(self):
        bb = app.bollinger_lower([1.0] * 19 + [2.0])
        self.assertAlmostEqual(bb["mean"], 1.05)
        self.assertAlmostEqual(bb["lower"], 1.05 - 2 * bb["sd"])
        self.assertIsNone(app.bollinger_lower([1.0] * 19))

    def test_sb1_levels(self):
        closes = [1.0 + 0.001 * i for i in range(60)]
        pool = {**POOL, "price_usd": closes[-1]}
        result = app.evaluate(pool, candles(closes), INFO, now_ts=1_700_000_000 + 61 * 3600)
        sig = result["signal"]
        self.assertAlmostEqual(sig["pending_entry"], sig["bb_lower"] * 0.96)
        self.assertAlmostEqual(sig["stop_loss"], sig["pending_entry"] * 0.99)
        self.assertAlmostEqual(sig["take_profit"], sig["pending_entry"] * 1.04)
        self.assertIn(result["decision"], ("WAIT", "ARMED", "IN_ZONE"))

    def test_safety_gate_rejects(self):
        bad = {**INFO, "mint_authority": "yes",
               "holders": {"distribution_percentage": {"top_10": "80"}}}
        result = app.evaluate({**POOL, "reserve_usd": 1_000},
                              candles([1.0] * 60), bad,
                              now_ts=1_700_000_000 + 61 * 3600)
        self.assertEqual(result["decision"], "REJECTED")
        self.assertGreaterEqual(len(result["reject_reasons"]), 3)

    def test_gap_stats(self):
        rows = candles([100.0, 100.0, 100.0])
        rows[1]["open"] = 98.0   # -2% gap down
        stats = app.gap_stats(rows)
        self.assertEqual(stats["samples"], 2)
        self.assertEqual(stats["gap_down_ge_1pct"], 50.0)

    def test_paper_plan_gap_stress_is_worse_than_model_sl(self):
        plan = app.paper_plan(100.0, 10_000.0)
        self.assertLess(plan["gap_stress_pnl_usd"], plan["model_sl_pnl_usd"])
        self.assertGreater(plan["model_tp_pnl_usd"], 0)

    def test_sample_scan_is_labelled(self):
        result = app.sample_scan(10_000.0)
        self.assertEqual(result["mode"], "sample")
        self.assertIn("not market data", result["source"])
        self.assertTrue(result["candidates"])

    def test_normalize_pools(self):
        payload = {"data": [{"attributes": {
                        "address": "poolA", "name": "ABC / SOL",
                        "base_token_price_usd": "0.5", "reserve_in_usd": "100000",
                        "volume_usd": {"h24": "50000"},
                        "price_change_percentage": {"h24": "3.2"}},
                    "relationships": {
                        "base_token": {"data": {"id": "solana_MintABC"}},
                        "dex": {"data": {"id": "orca"}}}}],
                   "included": [{"id": "solana_MintABC",
                                 "attributes": {"address": "MintABC",
                                                "symbol": "ABC", "name": "Abc"}}]}
        pools = app.normalize_pools(payload)
        self.assertEqual(pools[0]["symbol"], "ABC")
        self.assertEqual(pools[0]["token_address"], "MintABC")


if __name__ == "__main__":
    unittest.main()
