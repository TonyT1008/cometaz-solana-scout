import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cometaz  # noqa: E402

NOW = 1_797_045_300.0
POOL = {"pool_address": "p1", "token_address": "m1", "symbol": "TEST",
        "pair": "TEST / SOL", "quote_symbol": "SOL", "dex": "raydium",
        "price_usd": 1.0, "reserve_usd": 900_000, "volume_24h_usd": 400_000,
        "tx_24h": 5_000, "buys_24h": 2_600, "sells_24h": 2_400,
        "pool_created_at": "2026-01-01T00:00:00Z"}
INFO = {"gt_score": 85, "mint_authority": "no", "freeze_authority": "no",
        "is_honeypot": False,
        "holders": {"count": 20_000,
                    "distribution_percentage": {"top_10": "18.5"}}}


def candles(n=120, start=1.0, drift=0.002):
    out, price = [], start
    base_ts = int(NOW) - n * 4 * 3600
    for i in range(n):
        close = price * (1 + drift)
        out.append({"ts": base_ts + i * 4 * 3600, "open": price,
                    "high": close * 1.01, "low": price * 0.99,
                    "close": close, "volume": 10_000.0})
        price = close
    return out


class TestCometaz(unittest.TestCase):
    def test_stable_gate_pass_and_fail(self):
        pool = dict(POOL)
        self.assertEqual(cometaz.gate_check(pool, INFO, "stable", NOW), [])
        bad = {**INFO, "mint_authority": "yes"}
        self.assertTrue(cometaz.gate_check(dict(POOL), bad, "stable", NOW))
        young = {**POOL, "pool_created_at": "2026-12-09T00:00:00Z"}
        self.assertTrue(cometaz.gate_check(young, INFO, "emerging", NOW))

    def test_score_uses_closed_candles_only(self):
        rows = candles()
        sol = {c["ts"]: 100.0 for c in rows}
        pool = dict(POOL)
        cometaz.gate_check(pool, INFO, "stable", NOW)
        pool["trades_flow"] = {"net_ratio": 0.1, "largest_share": 0.05}
        scored, err = cometaz.score_candidate(pool, rows, sol, NOW)
        self.assertIsNone(err)
        self.assertGreater(scored["score"], 50)
        self.assertEqual(scored["metrics"]["candles_4h_closed"], 120)
        self.assertGreater(scored["metrics"]["rel_rate_change_pct"]["168h"], 0)

    def test_score_rejects_short_history(self):
        rows = candles(30)
        sol = {c["ts"]: 100.0 for c in rows}
        scored, err = cometaz.score_candidate(dict(POOL), rows, sol, NOW)
        self.assertIsNone(scored)
        self.assertIn("aligned", err)

    def test_grade(self):
        self.assertEqual(cometaz.grade(80), "A")
        self.assertEqual(cometaz.grade(65), "B")
        self.assertEqual(cometaz.grade(40), "C")


if __name__ == "__main__":
    unittest.main()
